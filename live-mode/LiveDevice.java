import java.io.IOException;
import java.io.InputStream;
import java.io.StringReader;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.Duration;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import javax.xml.parsers.DocumentBuilderFactory;
import org.w3c.dom.Document;
import org.w3c.dom.Element;
import org.w3c.dom.Node;
import org.w3c.dom.NodeList;
import org.xml.sax.InputSource;

/**
 * Test Buddy live mode: drive an Android app on a real device, one action at a time, and record
 * every action with the locator that worked. An AI assistant (GitHub Copilot, Claude) runs these
 * commands, looks at each screen, and at the end turns the recording into test code.
 *
 * Works with a local emulator (through a local Appium server) or a Perfecto device.
 * Needs only Java 17+: no Maven, no libraries. Run it straight from source:
 *
 *   java LiveDevice.java start          open the app on the device
 *   java LiveDevice.java screen         list what is on the screen (numbered), save a screenshot
 *                                       (screen --all also lists layout containers)
 *   java LiveDevice.java tap 5          tap element 5 from the last screen list
 *   java LiveDevice.java tap id=loginBtn
 *   java LiveDevice.java type 3 bod@example.com
 *   java LiveDevice.java type 3 config:testUsername  types testUsername from live.properties
 *   java LiveDevice.java type 4 config:testPassword  types testPassword from live.properties (hidden):
 *                                                   credentials never appear in a command or a chat
 *   java LiveDevice.java type 4 env:TEST_PASSWORD   the same, from an environment variable
 *   java LiveDevice.java check 7 "Enter Password"    check an element shows (and its text)
 *   java LiveDevice.java scroll "Sauce Labs Onesie"  scroll until this text is visible
 *   java LiveDevice.java back | hide-keyboard
 *   java LiveDevice.java note "User is on the login screen"
 *   java LiveDevice.java log            show the recorded actions
 *   java LiveDevice.java stop           close the session (always do this: it frees the device), then write
 *                                       the recording as code (RecordedTest.java) and open it in Notepad
 *   java LiveDevice.java code           write the code again (code --no-open: don't open Notepad)
 *
 * Locators: id=..., text=..., textcontains=..., desc=... (content-desc), xpath=...
 * Add |2 to pick the 2nd match, e.g. id=titleTV|2.
 *
 * Settings come from live.properties (see live.properties.example). The Perfecto security token
 * is read only from the PERFECTO_TOKEN environment variable and is never printed or saved.
 */
public class LiveDevice {

    private static final HttpClient HTTP = HttpClient.newBuilder()
            .connectTimeout(Duration.ofSeconds(30)).build();
    private static final String ELEMENT_KEY = "element-6066-11e4-a07c-4f20b6213f53";
    private static final int FIND_TIMEOUT_MS = 10_000;

    private static final Properties CONFIG = new Properties();
    private static final Properties SESSION = new Properties();
    private static Path configFile;
    private static Path workDir;

    public static void main(String[] args) {
        if (args.length == 0 || args[0].equals("help") || args[0].equals("--help")) {
            usage();
            return;
        }
        try {
            loadConfig();
            String command = args[0];
            String[] rest = Arrays.copyOfRange(args, 1, args.length);
            switch (command) {
                case "start" -> start();
                case "screen" -> screen(rest);
                case "tap" -> tap(rest);
                case "type" -> type(rest);
                case "check" -> check(rest);
                case "scroll" -> scroll(rest);
                case "back" -> back();
                case "hide-keyboard" -> hideKeyboard();
                case "note" -> note(rest);
                case "log" -> printLog();
                case "stop" -> stop();
                case "code" -> code(rest);
                default -> throw new LiveError("Unknown command '" + command + "'. Run: java LiveDevice.java help");
            }
        } catch (LiveError e) {
            System.out.println("ERROR: " + scrub(e.getMessage()));
            System.exit(1);
        } catch (Exception e) {
            System.out.println("ERROR: " + scrub(String.valueOf(e)));
            System.exit(1);
        }
    }

    // ------------------------------------------------------------------ commands

    private static void start() throws Exception {
        if (loadSession()) {
            throw new LiveError("A session is already open. Run 'stop' first.");
        }
        String target = conf("target", "local").toLowerCase();
        String server;
        Map<String, Object> caps = new LinkedHashMap<>();
        caps.put("platformName", "Android");
        caps.put("appium:automationName", "UiAutomator2");
        caps.put("appium:newCommandTimeout", Integer.parseInt(conf("idleTimeoutSeconds", "900")));
        if (!conf("appPackage", "").isEmpty()) caps.put("appium:appPackage", conf("appPackage", ""));
        if (!conf("appActivity", "").isEmpty()) caps.put("appium:appActivity", conf("appActivity", ""));
        // Accept whatever screen the app opens on: many apps show a splash activity that hands over to another one,
        // and Appium would otherwise fail with "activity never started".
        caps.put("appium:appWaitActivity", conf("appWaitActivity", "*"));
        caps.put("appium:appWaitDuration", 60_000);
        caps.put("appium:autoGrantPermissions", true);

        if (target.equals("perfecto")) {
            String cloud = required("cloudName");
            String host = cloud.contains(".") ? cloud : cloud + ".perfectomobile.com";
            server = "https://" + host + "/nexperience/perfectomobile/wd/hub";
            Map<String, Object> perfecto = new LinkedHashMap<>();
            perfecto.put("securityToken", token());
            perfecto.put("scriptName", "Test Buddy live session");
            perfecto.put("autoInstrument", true);
            putIfSet(perfecto, "app", conf("app", ""));
            putIfSet(perfecto, "appPackage", conf("appPackage", ""));
            putIfSet(perfecto, "model", conf("model", ""));
            putIfSet(perfecto, "deviceName", conf("deviceName", ""));
            putIfSet(perfecto, "platformVersion", conf("platformVersion", ""));
            if (conf("useVirtualDevice", "false").equalsIgnoreCase("true")) {
                perfecto.put("useVirtualDevice", true);
            }
            caps.put("perfecto:options", perfecto);
        } else {
            server = trimSlash(conf("localAppiumUrl", "http://127.0.0.1:4723"));
            String app = conf("localApp", "");
            if (!app.isEmpty()) {
                Path apk = Path.of(app);
                if (!Files.isRegularFile(apk)) throw new LiveError("localApp not found: " + app);
                caps.put("appium:app", apk.toAbsolutePath().toString());
            }
            caps.put("appium:uiautomator2ServerLaunchTimeout", 120_000);
            putIfSet(caps, "appium:udid", conf("localDevice", ""));
        }

        // start this session's files clean (before opening the device, so a file problem never leaves a session open)
        Path screens = workDir.resolve("screens");
        Files.createDirectories(screens);
        try (var old = Files.list(screens)) {
            for (Path p : old.toList()) {
                try {
                    Files.delete(p);
                } catch (IOException ignored) {
                    // a synced or open file: it will be overwritten
                }
            }
        }
        Files.deleteIfExists(workDir.resolve("last-screen.tsv"));
        for (String name : new String[] {"actions.md", "actions.tsv", "RecordedTest.java"}) {
            Path current = workDir.resolve(name);
            if (!Files.exists(current)) continue;
            String previousName = name.replaceFirst("\\.", "-previous.");
            Files.copy(current, workDir.resolve(previousName), java.nio.file.StandardCopyOption.REPLACE_EXISTING);
            Files.writeString(current, "", StandardCharsets.UTF_8); // emptied; rewritten below
        }

        System.out.println("Opening the app on " + (target.equals("perfecto") ? "Perfecto" : "the local device")
                + " (this can take a minute)...");
        Map<String, Object> body = Map.of("capabilities",
                Map.of("alwaysMatch", caps, "firstMatch", List.of(Map.of())));
        Object value = request("POST", server + "/session", body, Duration.ofMinutes(6));
        String sessionId = str(((Map<?, ?>) value).get("sessionId"));
        if (sessionId.isEmpty()) throw new LiveError("The server did not return a session id.");

        SESSION.clear();
        SESSION.setProperty("server", server);
        SESSION.setProperty("sessionId", sessionId);
        SESSION.setProperty("target", target);
        SESSION.setProperty("step", "0");
        SESSION.setProperty("screen", "0");
        saveSession();

        Path log = workDir.resolve("actions.md");
        String header = "# Test Buddy live session\n\n"
                + "- Started: " + LocalDateTime.now().format(DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm")) + "\n"
                + "- Target: " + target + "\n"
                + "- App package: " + conf("appPackage", "(not set)") + "\n\n"
                + "| # | Action | Locator | Value | Element | Result |\n"
                + "|---|---|---|---|---|---|\n";
        Files.writeString(log, header, StandardCharsets.UTF_8);
        System.out.println("Session started. Next: java LiveDevice.java screen");
    }

    private static boolean showAll;

    private static void screen(String[] args) throws Exception {
        needSession();
        showAll = args.length > 0 && args[0].equals("--all");
        String xml = str(session("GET", "/source", null));
        int number = Integer.parseInt(SESSION.getProperty("screen", "0")) + 1;
        SESSION.setProperty("screen", String.valueOf(number));
        saveSession();

        String name = String.format("%02d", number);
        Files.createDirectories(workDir.resolve("screens"));
        Files.writeString(workDir.resolve("screens/" + name + ".xml"), xml, StandardCharsets.UTF_8);
        String shot = "";
        try {
            byte[] png = Base64.getMimeDecoder().decode(str(session("GET", "/screenshot", null)));
            Path file = workDir.resolve("screens/" + name + ".png");
            Files.write(file, png);
            shot = file.toAbsolutePath().toString();
        } catch (Exception e) {
            shot = "(screenshot not available: " + e.getMessage() + ")";
        }
        String activity = "";
        try {
            activity = str(session("GET", "/appium/device/current_activity", null));
        } catch (Exception ignored) {
            // not every server supports this
        }

        List<Item> items = parseScreen(xml);
        StringBuilder tsv = new StringBuilder();
        System.out.println("Screen " + number + (activity.isEmpty() ? "" : " (" + activity + ")")
                + ": " + items.size() + " elements");
        System.out.println("Screenshot: " + shot);
        for (int i = 0; i < items.size(); i++) {
            Item it = items.get(i);
            System.out.println("[" + (i + 1) + "] " + it.describe() + "   -> " + it.locator);
            tsv.append(i + 1).append('\t').append(it.locator).append('\t').append(it.describe()).append('\n');
        }
        if (items.isEmpty()) System.out.println("(nothing readable on screen: it may still be loading; run screen again)");
        Files.writeString(workDir.resolve("last-screen.tsv"), tsv.toString(), StandardCharsets.UTF_8);
    }

    private static void tap(String[] args) throws Exception {
        needSession();
        if (args.length != 1) throw new LiveError("Usage: tap <number from screen | locator>");
        Target t = resolve(args[0]);
        String element = find(t.locator);
        session("POST", "/element/" + element + "/click", Map.of());
        record("tap", t.locator, "", t.description, "ok");
        System.out.println("Tapped " + t.locator);
    }

    private static void type(String[] args) throws Exception {
        needSession();
        boolean hide = args.length > 0 && args[0].equals("--hide");
        if (hide) args = Arrays.copyOfRange(args, 1, args.length);
        if (args.length < 2) throw new LiveError("Usage: type [--hide] <number | locator> <text | config:KEY | env:VARIABLE>");
        Target t = resolve(args[0]);
        String text = String.join(" ", Arrays.copyOfRange(args, 1, args.length));
        // config:KEY types a value from live.properties (for example config:testUsername, config:testPassword) and
        // env:NAME the value of an environment variable, so credentials never have to be written in a command or a
        // chat. Values whose key looks secret (password, pin, otp, secret, token) are always hidden.
        String fromEnv = text.matches("env:[A-Za-z_][A-Za-z0-9_]*") ? text.substring(4) : null;
        String fromConfig = text.matches("config:[A-Za-z_][A-Za-z0-9_.]*") ? text.substring(7) : null;
        if (fromEnv != null) {
            String value = System.getenv(fromEnv);
            if (value == null || value.isEmpty()) {
                throw new LiveError("The environment variable " + fromEnv + " is not set (or empty). Set it as a user "
                        + "environment variable, then restart the IDE / terminal so this session can see it.");
            }
            text = value;
            hide = true;
        } else if (fromConfig != null) {
            String value = conf(fromConfig, "");
            if (value.isEmpty()) {
                throw new LiveError("'" + fromConfig + "' is not set in live.properties. Add the line "
                        + fromConfig + "=<value> there (the file stays on this computer and is not committed).");
            }
            text = value;
            if (fromConfig.toLowerCase().matches(".*(pass|pin|otp|secret|token).*")) hide = true;
        }
        String source = fromEnv != null ? fromEnv : fromConfig != null ? "live.properties " + fromConfig : null;
        String element = find(t.locator);
        session("POST", "/element/" + element + "/clear", Map.of());
        session("POST", "/element/" + element + "/value", Map.of("text", text));
        record("type", t.locator, hide ? "(hidden: use a TestData value" + (source != null ? ", from " + source : "") + ")"
                : text, t.description, "ok");
        System.out.println("Typed into " + t.locator + (hide ? " (text hidden)" : ": " + text));
    }

    private static void check(String[] args) throws Exception {
        needSession();
        if (args.length < 1) throw new LiveError("Usage: check <number | locator> [expected text]");
        Target t = resolve(args[0]);
        String expected = args.length > 1 ? String.join(" ", Arrays.copyOfRange(args, 1, args.length)) : "";
        String element;
        try {
            element = find(t.locator);
        } catch (LiveError e) {
            record("check", t.locator, expected, t.description, "FAIL: not shown");
            System.out.println("CHECK FAILED: " + t.locator + " is not on the screen.");
            return;
        }
        String actual = str(session("GET", "/element/" + element + "/text", null)).trim();
        if (expected.isEmpty() || actual.equals(expected.trim())) {
            record("check", t.locator, expected, t.description, "ok" + (expected.isEmpty() ? " (shown)" : ""));
            System.out.println("CHECK OK: " + t.locator + " shows \"" + actual + "\"");
        } else {
            record("check", t.locator, expected, t.description, "FAIL: actual \"" + actual + "\"");
            System.out.println("CHECK FAILED: " + t.locator + " shows \"" + actual + "\", expected \"" + expected + "\"");
        }
    }

    private static void scroll(String[] args) throws Exception {
        needSession();
        if (args.length < 1) throw new LiveError("Usage: scroll <visible text to scroll to>");
        String text = String.join(" ", args);
        String selector = "new UiScrollable(new UiSelector().scrollable(true))"
                + ".scrollIntoView(new UiSelector().text(" + javaString(text) + "))";
        findWith("-android uiautomator", selector, 1);
        record("scroll", "text=" + text, "", "", "ok");
        System.out.println("Scrolled to \"" + text + "\"");
    }

    private static void back() throws Exception {
        needSession();
        session("POST", "/back", Map.of());
        record("back", "", "", "", "ok");
        System.out.println("Pressed Back");
    }

    private static void hideKeyboard() throws Exception {
        needSession();
        try {
            session("POST", "/appium/device/hide_keyboard", Map.of());
        } catch (LiveError e) {
            // keyboard was not open: nothing to do
        }
        record("hide-keyboard", "", "", "", "ok");
        System.out.println("Keyboard hidden");
    }

    private static void note(String[] args) throws Exception {
        needSession();
        String text = String.join(" ", args);
        record("note", "", text, "", "");
        System.out.println("Noted: " + text);
    }

    private static void printLog() throws IOException {
        Path log = workDir.resolve("actions.md");
        if (!Files.exists(log)) throw new LiveError("No recording yet. Run start first.");
        System.out.print(Files.readString(log, StandardCharsets.UTF_8));
        System.out.println("\nRecording file: " + log.toAbsolutePath());
    }

    private static void stop() throws Exception {
        if (!loadSession()) {
            System.out.println("No open session.");
            return;
        }
        try {
            request("DELETE", SESSION.getProperty("server") + "/session/" + SESSION.getProperty("sessionId"),
                    null, Duration.ofSeconds(60));
        } catch (Exception e) {
            System.out.println("Note: the server did not confirm the stop (" + scrub(e.getMessage()) + ")");
        }
        Files.deleteIfExists(workDir.resolve("session.properties"));
        System.out.println("Session closed. Recording: " + workDir.resolve("actions.md").toAbsolutePath());
        if (Files.exists(workDir.resolve("actions.tsv"))) {
            generateCode(conf("openCodeInNotepad", "true").equalsIgnoreCase("true"));
        }
    }

    // ------------------------------------------------------------------ code from the recording

    private static void code(String[] args) throws Exception {
        boolean open = !(args.length > 0 && args[0].equals("--no-open"));
        generateCode(open);
    }

    /**
     * Turns actions.tsv into a reusable Java (Appium + TestNG) test (RecordedTest.java) and a Cucumber
     * Scenario Outline (RecordedTest.feature), and opens both in Notepad. Nothing is written inline in the test: locators are named
     * constants, values are in a test-data section, and every action is a public reusable method.
     */
    private static void generateCode(boolean open) throws Exception {
        Path tsv = workDir.resolve("actions.tsv");
        if (!Files.exists(tsv)) throw new LiveError("No recording yet. Run start and some actions first.");
        List<String[]> rows = new ArrayList<>();
        for (String line : Files.readAllLines(tsv, StandardCharsets.UTF_8)) {
            if (!line.isBlank()) rows.add(Arrays.copyOf(line.split("\t", -1), 5)); // action, locator, value, result, element
        }

        String firstNote = "";
        for (String[] r : rows) {
            if (r[0].equals("note") && !nz(r[2]).isEmpty()) { firstNote = r[2]; break; }
        }
        String scenario = firstNote.replaceFirst("(?i)^scenario:\\s*", "").trim();
        if (scenario.isEmpty()) scenario = "recorded scenario";
        String method = methodName(scenario);
        String pkg = conf("appPackage", "");

        Map<String, String> locatorNames = new LinkedHashMap<>(); // recorded locator -> constant name
        Map<String, String> locatorDecls = new LinkedHashMap<>(); // constant name -> By expression
        Map<String, String> data = new LinkedHashMap<>();         // constant name -> Java literal
        boolean needsPassword = false;
        StringBuilder body = new StringBuilder();
        boolean noteSeen = false;

        for (String[] r : rows) {
            String action = r[0], loc = nz(r[1]), value = nz(r[2]), result = nz(r[3]), element = nz(r[4]);
            boolean hidden = value.startsWith("(hidden");
            String what = friendly(loc, element);
            String ref = loc.isEmpty() || action.equals("scroll") ? "" : locatorRef(loc, locatorNames, locatorDecls);
            switch (action) {
                case "note" -> {
                    if (noteSeen || !value.equals(firstNote)) {
                        body.append("        // Note: ").append(value).append("\n");
                    }
                    noteSeen = true;
                    continue;
                }
                case "tap" -> {
                    body.append("        step(\"Tap ").append(esc(what)).append("\");\n");
                    body.append("        tap(").append(ref).append(");\n");
                }
                case "type" -> {
                    String dataName = hidden ? "TEST_PASSWORD"
                            : dataConstant(data, constBase(loc) + "_VALUE", "\"" + esc(value) + "\"");
                    needsPassword |= hidden;
                    body.append("        step(\"Type into ").append(esc(what)).append("\");\n");
                    body.append("        type(").append(ref).append(", ").append(dataName).append(");\n");
                }
                case "hide-keyboard" -> body.append("        hideKeyboardIfShown();\n");
                case "back" -> {
                    body.append("        step(\"Press Back\");\n");
                    body.append("        pressBack();\n");
                }
                case "scroll" -> {
                    String text = loc.startsWith("text=") ? loc.substring(5) : loc;
                    String c = dataConstant(data, "SCROLL_TO_" + upperSnake(text), "\"" + esc(text) + "\"");
                    body.append("        step(\"Scroll to ").append(esc(text)).append("\");\n");
                    body.append("        scrollToText(").append(c).append(");\n");
                }
                case "check" -> {
                    boolean failed = result.startsWith("FAIL");
                    if (!value.isEmpty() && what.equals("\"" + value + "\"")) {
                        String plain = loc.replaceAll("\\|\\d+$", "");
                        what = plain.contains("=") ? plain.substring(plain.indexOf('=') + 1) : plain;
                    }
                    if (failed) {
                        body.append("        // FAILED during the live session (").append(result)
                                .append("). This check will fail until the app is fixed.\n");
                    }
                    body.append("        step(\"Check ").append(esc(what))
                            .append(value.isEmpty() ? " is shown" : " shows \\\"" + esc(value) + "\\\"").append("\");\n");
                    if (value.isEmpty()) {
                        body.append("        verifyShown(").append(ref).append(");\n");
                    } else {
                        String c = dataConstant(data, "EXPECTED_" + constBase(loc), "\"" + esc(value) + "\"");
                        body.append("        verifyText(").append(ref).append(", ").append(c).append(");\n");
                    }
                }
                default -> { continue; }
            }
            body.append("\n");
        }

        String generated = LocalDateTime.now().format(DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm"));
        StringBuilder out = new StringBuilder();
        out.append("// Generated by Test Buddy live mode on ").append(generated).append("\n")
           .append("// From the recording: ").append(workDir.resolve("actions.md").toAbsolutePath()).append("\n")
           .append("// Every locator below was used successfully on the device during the session.\n")
           .append("//\n")
           .append("// Nothing is hard-coded in the test method: change values in TEST DATA, locators in LOCATORS.\n")
           .append("// The REUSABLE ACTIONS at the bottom work on any screen: use them for other validations,\n")
           .append("// or move them into your project's base page / base test.\n")
           .append("// To fit your project's style, ask Copilot: \"Rewrite this recorded test in this project's style,\n")
           .append("// reusing existing page methods / Gherkin steps.\"\n");
        if (needsPassword) {
            out.append("// The password typed (hidden) during the session is read from the TEST_PASSWORD environment\n")
               .append("// variable. Set it to the test account's password; never write a real password in code.\n");
        }
        out.append("// Cucumber: a complete package for this session (Scenario Outline, step definitions, reusable\n")
           .append("// actions, hooks, runner) is in PASTE-ME.txt and the cucumber folder next to this file.\n\n");
        Path pasteMe = generateCucumber(rows, scenario, method, generated);
        out.append("import io.appium.java_client.AppiumBy;\n")
           .append("import io.appium.java_client.android.AndroidDriver;\n")
           .append("import org.openqa.selenium.By;\n")
           .append("import org.openqa.selenium.StaleElementReferenceException;\n")
           .append("import org.openqa.selenium.TimeoutException;\n")
           .append("import org.openqa.selenium.WebElement;\n")
           .append("import org.openqa.selenium.support.ui.ExpectedConditions;\n")
           .append("import org.openqa.selenium.support.ui.WebDriverWait;\n")
           .append("import org.testng.Assert;\n")
           .append("import org.testng.annotations.Test;\n\n")
           .append("import java.time.Duration;\n")
           .append("import java.util.List;\n\n")
           .append("public class RecordedTest {\n\n")
           .append("    // Use your project's driver here (for example from your BaseTest).\n")
           .append("    protected AndroidDriver driver;\n\n")
           .append("    private static final String APP_PACKAGE = \"").append(esc(pkg)).append("\";\n\n")
           .append("    // ---------- TEST DATA ----------\n");
        if (needsPassword) {
            out.append("    private static final String TEST_PASSWORD = System.getenv().getOrDefault(\"TEST_PASSWORD\", \"\");\n");
        }
        for (Map.Entry<String, String> d : data.entrySet()) {
            out.append("    private static final String ").append(d.getKey()).append(" = ").append(d.getValue()).append(";\n");
        }
        out.append("\n    // ---------- LOCATORS (proven on the device) ----------\n");
        for (Map.Entry<String, String> l : locatorDecls.entrySet()) {
            out.append("    private static final By ").append(l.getKey()).append(" = ").append(l.getValue()).append(";\n");
        }
        out.append("\n")
           .append("    @Test(description = \"").append(esc(scenario)).append("\")\n")
           .append("    public void ").append(method).append("() {\n")
           .append(body.length() > 0 ? body.substring(0, body.length() - 1) : "")
           .append("    }\n")
           .append(REUSABLE_ACTIONS)
           .append("}\n");

        Path file = workDir.resolve("RecordedTest.java");
        Files.writeString(file, scrub(out.toString()), StandardCharsets.UTF_8);
        System.out.println("Code from this session: " + file.toAbsolutePath());
        System.out.println("Cucumber package (feature, steps, reusable actions, hooks, runner): "
                + workDir.resolve("cucumber").toAbsolutePath());
        System.out.println("Everything in one file: " + pasteMe.toAbsolutePath());
        if (open) openInEditor(pasteMe);
    }

    private static String pad(String s, int width) {
        return s + " ".repeat(Math.max(0, width - s.length()));
    }

    /** Generic, public actions added to every generated test. */
    private static final String REUSABLE_ACTIONS = """

                // ---------- REUSABLE ACTIONS: work on any screen, for any validation ----------

                private static By id(String shortId) {
                    return AppiumBy.id(APP_PACKAGE + ":id/" + shortId);
                }

                private static By text(String visibleText) {
                    return AppiumBy.androidUIAutomator("new UiSelector().text(\\"" + visibleText + "\\")");
                }

                /** Waits up to 10 s until there are at least n matches and returns the n-th (1 = first). */
                public WebElement find(By by, int n) {
                    return new WebDriverWait(driver, Duration.ofSeconds(20)).until(d -> {
                        List<WebElement> all = d.findElements(by);
                        return all.size() >= n ? all.get(n - 1) : null;
                    });
                }

                public WebElement find(By by) {
                    return find(by, 1);
                }

                /** Taps the n-th match; waits and retries while the screen is still changing. */
                public void tap(By by, int n) {
                    new WebDriverWait(driver, Duration.ofSeconds(20)).ignoring(StaleElementReferenceException.class)
                            .until(d -> {
                                List<WebElement> all = d.findElements(by);
                                if (all.size() < n) return false;
                                all.get(n - 1).click();
                                return true;
                            });
                }

                public void tap(By by) {
                    tap(by, 1);
                }

                /** Clears the n-th matching field and types the value. */
                public void type(By by, int n, String value) {
                    new WebDriverWait(driver, Duration.ofSeconds(20)).ignoring(StaleElementReferenceException.class)
                            .until(d -> {
                                List<WebElement> all = d.findElements(by);
                                if (all.size() < n) return false;
                                all.get(n - 1).clear();
                                all.get(n - 1).sendKeys(value);
                                return true;
                            });
                }

                public void type(By by, String value) {
                    type(by, 1, value);
                }

                /** The text of the n-th match, trimmed. */
                public String textOf(By by, int n) {
                    return new WebDriverWait(driver, Duration.ofSeconds(20)).ignoring(StaleElementReferenceException.class)
                            .until(d -> {
                                List<WebElement> all = d.findElements(by);
                                return all.size() >= n ? all.get(n - 1).getText().trim() : null;
                            });
                }

                public String textOf(By by) {
                    return textOf(by, 1);
                }

                /** A price or amount as a number: "$ 49.99" becomes 49.99. */
                public double amountOf(By by, int n) {
                    return Double.parseDouble(textOf(by, n).replaceAll("[^0-9.]", ""));
                }

                public double amountOf(By by) {
                    return amountOf(by, 1);
                }

                /** How many elements match right now (for lists). */
                public int countOf(By by) {
                    return driver.findElements(by).size();
                }

                /** True if the element becomes visible within 5 s. */
                public boolean isShown(By by) {
                    try {
                        new WebDriverWait(driver, Duration.ofSeconds(5)).until(ExpectedConditions.visibilityOfElementLocated(by));
                        return true;
                    } catch (Exception e) {
                        return false;
                    }
                }

                /** Fails unless the n-th match shows exactly this text (waits up to 10 s for it). */
                public void verifyText(By by, int n, String expected) {
                    String[] last = {""};
                    try {
                        new WebDriverWait(driver, Duration.ofSeconds(20)).ignoring(StaleElementReferenceException.class)
                                .until(d -> {
                                    List<WebElement> all = d.findElements(by);
                                    if (all.size() < n) return false;
                                    last[0] = all.get(n - 1).getText().trim();
                                    return last[0].equals(expected);
                                });
                    } catch (TimeoutException e) {
                        // reported by the assertion below
                    }
                    Assert.assertEquals(last[0], expected, "Text of " + by + (n > 1 ? " (match " + n + ")" : ""));
                }

                public void verifyText(By by, String expected) {
                    verifyText(by, 1, expected);
                }

                /** Fails unless the amount shown equals the expected number (e.g. a price). */
                public void verifyAmount(By by, double expected) {
                    Assert.assertEquals(amountOf(by), expected, 0.001, "Amount shown by " + by);
                }

                public void verifyShown(By by) {
                    Assert.assertTrue(isShown(by), by + " should be shown");
                }

                public void verifyShown(By by, int n) {
                    Assert.assertTrue(find(by, n).isDisplayed(), by + " (match " + n + ") should be shown");
                }

                public void verifyNotShown(By by) {
                    Assert.assertFalse(isShown(by), by + " should not be shown");
                }

                /** Scrolls the screen until this text is visible. */
                public void scrollToText(String visibleText) {
                    driver.findElement(AppiumBy.androidUIAutomator(
                            "new UiScrollable(new UiSelector().scrollable(true)).scrollIntoView(new UiSelector().text(\\""
                                    + visibleText + "\\"))"));
                }

                public void pressBack() {
                    driver.navigate().back();
                }

                public void hideKeyboardIfShown() {
                    try {
                        if (driver.isKeyboardShown()) driver.hideKeyboard();
                    } catch (Exception ignored) {
                        // no keyboard open
                    }
                }

                /** Marks a step in the console. Replace with your project's step/report method. */
                public void step(String description) {
                    System.out.println("  - " + description);
                }
            """;

    /** Constant name for a recorded locator (declared once), plus ", n" when it is the n-th match. */
    private static String locatorRef(String locator, Map<String, String> names, Map<String, String> decls) {
        int occurrence = 1;
        String base = locator;
        int bar = base.lastIndexOf('|');
        if (bar > 0 && base.substring(bar + 1).matches("\\d+")) {
            occurrence = Integer.parseInt(base.substring(bar + 1));
            base = base.substring(0, bar);
        }
        String name = names.get(base);
        if (name == null) {
            name = uniqueName(constBase(base), decls);
            names.put(base, name);
            decls.put(name, byCode(base));
        }
        return occurrence > 1 ? name + ", " + occurrence : name;
    }

    /** A data constant for this value: reuses one with the same name base and value, else a new unique name. */
    private static String dataConstant(Map<String, String> data, String base, String literal) {
        for (Map.Entry<String, String> e : data.entrySet()) {
            if (e.getKey().replaceAll("_\\d+$", "").equals(base) && e.getValue().equals(literal)) return e.getKey();
        }
        String name = uniqueName(base, data);
        data.put(name, literal);
        return name;
    }

    private static String uniqueName(String base, Map<String, String> taken) {
        if (!taken.containsKey(base)) return base;
        int k = 2;
        while (taken.containsKey(base + "_" + k)) k++;
        return base + "_" + k;
    }

    /** UPPER_SNAKE name for a locator: id=menuIV -> MENU_IV, text=Log In -> LOG_IN_TEXT, desc=... -> ..._DESC. */
    private static String constBase(String locator) {
        String loc = locator.replaceAll("\\|\\d+$", "");
        int eq = loc.indexOf('=');
        String kind = eq < 0 ? "" : loc.substring(0, eq).toLowerCase();
        String value = eq < 0 ? loc : loc.substring(eq + 1);
        String pkgPrefix = conf("appPackage", "") + ":id/";
        if (value.startsWith(pkgPrefix)) value = value.substring(pkgPrefix.length());
        if (value.contains(":id/")) value = value.substring(value.indexOf(":id/") + 4);
        String name = switch (kind) {
            case "id" -> upperSnake(value);
            case "text", "textcontains" -> upperSnake(value) + "_TEXT";
            case "desc" -> upperSnake(value) + "_DESC";
            default -> "XPATH_ELEMENT";
        };
        return name.length() > 40 ? name.substring(0, 40).replaceAll("_+$", "") : name;
    }

    private static String upperSnake(String s) {
        String n = s.replaceAll("([a-z0-9])([A-Z])", "$1_$2").replaceAll("[^A-Za-z0-9]+", "_")
                .replaceAll("^_+|_+$", "").toUpperCase();
        if (n.isEmpty()) return "ELEMENT";
        return Character.isDigit(n.charAt(0)) ? "E_" + n : n;
    }

    // ------------------------------------------------------------------ Cucumber package from the recording

    /**
     * Writes a complete, runnable Cucumber + TestNG package for the recording into live-session/cucumber/:
     * the feature (Scenario Outline), generic step definitions, an element registry with the proven locators,
     * reusable actions, hooks that open/close the app, a runner, the Maven dependencies and a how-to. Also writes
     * PASTE-ME.txt with every file in one place. Returns the PASTE-ME.txt path.
     */
    private static Path generateCucumber(List<String[]> rows, String scenario, String method, String generated)
            throws IOException {
        String pkg = conf("codePackage", "recorded");
        String pkgPath = pkg.replace('.', '/');
        String appPackage = conf("appPackage", "");

        Map<String, String> elements = new LinkedHashMap<>();   // element name -> "byExpr|index"
        Map<String, String> examples = new LinkedHashMap<>();   // Examples column -> value
        StringBuilder steps = new StringBuilder();
        String firstNote = "";
        for (String[] r : rows) {
            if (r[0].equals("note") && !nz(r[2]).isEmpty()) { firstNote = r[2]; break; }
        }
        boolean firstWhen = true, firstThen = true, noteSeen = false, needsPassword = false;
        for (String[] r : rows) {
            String action = r[0], loc = nz(r[1]), value = nz(r[2]), result = nz(r[3]), element = nz(r[4]);
            boolean hidden = value.startsWith("(hidden");
            String when = firstWhen ? "    When " : "    And ";
            String then = firstThen ? "    Then " : "    And ";
            switch (action) {
                case "note" -> {
                    if (noteSeen || !value.equals(firstNote)) steps.append("    # ").append(value).append("\n");
                    noteSeen = true;
                }
                case "tap" -> {
                    String name = elementName(elements, loc, label(loc, element));
                    steps.append(when).append("I tap \"").append(name).append("\"\n");
                    firstWhen = false;
                }
                case "type" -> {
                    String name = elementName(elements, loc, idName(loc));
                    if (hidden) {
                        needsPassword = true;
                        steps.append(when).append("I enter the test password in \"").append(name).append("\"\n");
                    } else {
                        String col = column(examples, idName(loc), value);
                        steps.append(when).append("I enter \"<").append(col).append(">\" in \"").append(name).append("\"\n");
                    }
                    firstWhen = false;
                }
                case "hide-keyboard" -> steps.append(when).append("I hide the keyboard\n");
                case "back" -> {
                    steps.append(when).append("I press Back\n");
                    firstWhen = false;
                }
                case "scroll" -> {
                    String text = loc.startsWith("text=") ? loc.substring(5) : loc;
                    String col = column(examples, "scrollTo", text);
                    steps.append(when).append("I scroll to \"<").append(col).append(">\"\n");
                    firstWhen = false;
                }
                case "check" -> {
                    String name = elementName(elements, loc, idName(loc));
                    String failed = result.startsWith("FAIL") ? "    # FAILED in the live session: " + result : "";
                    if (value.isEmpty()) {
                        steps.append(then).append("I see \"").append(name).append("\" is shown").append(failed).append("\n");
                    } else {
                        String col = column(examples, "expected" + capitalize(idName(loc)), value);
                        steps.append(then).append("I see \"<").append(col).append(">\" in \"").append(name).append("\"")
                             .append(failed).append("\n");
                    }
                    firstThen = false;
                }
                default -> { }
            }
        }

        // ---- the files
        Map<String, String> files = new LinkedHashMap<>();
        String featurePath = "src/test/resources/features/" + pkgPath + "/" + method + ".feature";
        files.put(featurePath, featureText(scenario, method, generated, steps.toString(), examples, needsPassword));

        StringBuilder registry = new StringBuilder();
        for (Map.Entry<String, String> e : elements.entrySet()) {
            String[] parts = e.getValue().split("\\|(?=\\d+$)");
            registry.append("        add(\"").append(esc(e.getKey())).append("\", ").append(parts[0]).append(", ")
                    .append(parts[1]).append(");\n");
        }
        files.put("src/test/java/" + pkgPath + "/Elements.java", CUKE_ELEMENTS
                .replace("@PKG@", pkg).replace("@APP_PACKAGE@", esc(appPackage)).replace("@ELEMENTS@", registry.toString()));
        files.put("src/test/java/" + pkgPath + "/MobileActions.java", CUKE_ACTIONS.replace("@PKG@", pkg));
        files.put("src/test/java/" + pkgPath + "/Hooks.java", CUKE_HOOKS.replace("@PKG@", pkg));
        files.put("src/test/java/" + pkgPath + "/RecordedSteps.java", CUKE_STEPS.replace("@PKG@", pkg));
        files.put("src/test/java/" + pkgPath + "/RunRecordedTest.java", CUKE_RUNNER
                .replace("@PKG@", pkg).replace("@FEATURES@", "src/test/resources/features/" + pkgPath));
        files.put("pom-dependencies.xml", CUKE_POM);
        files.put("HOW-TO-RUN.md", CUKE_HOWTO.replace("@PKG@", pkg).replace("@PKG_PATH@", pkgPath)
                .replace("@FEATURE@", featurePath));

        Path dir = workDir.resolve("cucumber");
        if (Files.exists(dir)) {
            try (var old = Files.walk(dir)) {
                for (Path p : old.sorted(java.util.Comparator.reverseOrder()).toList()) {
                    try {
                        if (!p.equals(dir)) Files.delete(p);
                    } catch (IOException ignored) {
                        // a synced or open file: it is overwritten below
                    }
                }
            }
        }
        StringBuilder all = new StringBuilder();
        all.append("TEST BUDDY LIVE MODE: everything to paste into your project and run (generated ").append(generated)
           .append(")\n")
           .append("Scenario: ").append(scenario).append("\n")
           .append("The same files are also in: ").append(dir.toAbsolutePath()).append("\n")
           .append("Each file starts with a line ===== FILE: <path in your project> =====\n\n");
        for (Map.Entry<String, String> f : files.entrySet()) {
            Path target = dir.resolve(f.getKey());
            Files.createDirectories(target.getParent());
            Files.writeString(target, scrub(f.getValue()), StandardCharsets.UTF_8);
            all.append("===== FILE: ").append(f.getKey()).append(" =====\n").append(scrub(f.getValue())).append("\n");
        }
        Path pasteMe = workDir.resolve("PASTE-ME.txt");
        Files.writeString(pasteMe, all.toString(), StandardCharsets.UTF_8);
        return pasteMe;
    }

    private static String featureText(String scenario, String method, String generated, String steps,
                                      Map<String, String> examples, boolean needsPassword) {
        StringBuilder f = new StringBuilder();
        f.append("# Generated by Test Buddy live mode on ").append(generated).append("\n")
         .append("# Every step was performed on the device. Element names are defined in Elements.java.\n")
         .append("# Add rows to Examples to run the same steps with other data.\n");
        if (needsPassword) {
            f.append("# The password is not in this file: it is read from the TEST_PASSWORD environment variable.\n");
        }
        f.append("\n@recorded\n")
         .append("Feature: ").append(capitalize(scenario)).append("\n\n")
         .append("  @").append(method).append("\n")
         .append("  Scenario Outline: [<tcId>] - ").append(scenario).append("\n")
         .append("    Given the app is open\n")
         .append(steps)
         .append("\n    Examples:\n");
        List<String> header = new ArrayList<>(List.of("tcId"));
        List<String> row = new ArrayList<>(List.of("TC-LIVE-01"));
        for (Map.Entry<String, String> e : examples.entrySet()) {
            header.add(e.getKey());
            row.add(e.getValue().replace("|", "\\|"));
        }
        StringBuilder h = new StringBuilder("      |");
        StringBuilder r = new StringBuilder("      |");
        for (int k = 0; k < header.size(); k++) {
            int width = Math.max(header.get(k).length(), row.get(k).length());
            h.append(' ').append(pad(header.get(k), width)).append(" |");
            r.append(' ').append(pad(row.get(k), width)).append(" |");
        }
        return f.append(h).append("\n").append(r).append("\n").toString();
    }

    /** Registers the element under a unique, readable name and returns the name used in the feature file. */
    private static String elementName(Map<String, String> elements, String locator, String wanted) {
        int index = 1;
        String base = locator;
        int bar = base.lastIndexOf('|');
        if (bar > 0 && base.substring(bar + 1).matches("\\d+")) {
            index = Integer.parseInt(base.substring(bar + 1));
            base = base.substring(0, bar);
        }
        String target = byCode(base) + "|" + index;
        for (Map.Entry<String, String> e : elements.entrySet()) {
            if (e.getValue().equals(target) && (e.getKey().equals(wanted) || e.getKey().startsWith(wanted + " "))) {
                return e.getKey();
            }
        }
        String name = wanted;
        int k = 2;
        while (elements.containsKey(name)) name = wanted + " " + k++;
        elements.put(name, target);
        return name;
    }

    /** A readable name for a tapped element: its text, else its description, else its id. */
    private static String label(String locator, String element) {
        String plain = locator.replaceAll("\\|\\d+$", "");
        if (plain.startsWith("text=")) return plain.substring(5);
        String desc = between(element, "desc=\"", "\"");
        if (!desc.isEmpty() && !desc.endsWith("...")) return desc;
        String text = between(element, "text=\"", "\"");
        if (!text.isEmpty() && !text.equals("***") && !text.endsWith("...")) return text;
        return idName(locator);
    }

    /** The short id (or value) of a locator: id=com.app:id/nameET -> nameET. */
    private static String idName(String locator) {
        String plain = locator.replaceAll("\\|\\d+$", "");
        String value = plain.contains("=") ? plain.substring(plain.indexOf('=') + 1) : plain;
        if (value.contains(":id/")) value = value.substring(value.indexOf(":id/") + 4);
        return value;
    }

    /** An Examples column for this value (reused when the same column already holds it). */
    private static String column(Map<String, String> examples, String base, String value) {
        String clean = base.replaceAll("[^A-Za-z0-9]", "");
        if (clean.isEmpty()) clean = "value";
        clean = Character.toLowerCase(clean.charAt(0)) + clean.substring(1);
        for (Map.Entry<String, String> e : examples.entrySet()) {
            if (e.getKey().replaceAll("\\d+$", "").equals(clean) && e.getValue().equals(value)) return e.getKey();
        }
        String name = clean;
        int k = 2;
        while (examples.containsKey(name)) name = clean + k++;
        examples.put(name, value);
        return name;
    }

    private static String capitalize(String s) {
        return s.isEmpty() ? s : Character.toUpperCase(s.charAt(0)) + s.substring(1);
    }

    private static final String CUKE_ELEMENTS = """
            package @PKG@;

            import io.appium.java_client.AppiumBy;
            import org.openqa.selenium.By;

            import java.util.LinkedHashMap;
            import java.util.Map;

            /**
             * Every element the feature files refer to, by name. The locators were used successfully on the device
             * during the live session. Add more elements here to use them in other scenarios.
             */
            public final class Elements {

                public static final String APP_PACKAGE = "@APP_PACKAGE@";

                /** A locator plus which match to use (1 = first) when several elements match it. */
                public record Target(By by, int index) {}

                private static final Map<String, Target> BY_NAME = new LinkedHashMap<>();

                static {
            @ELEMENTS@    }

                private Elements() {}

                public static Target get(String name) {
                    Target target = BY_NAME.get(name);
                    if (target == null) {
                        throw new IllegalArgumentException("Unknown element \\"" + name + "\\". Add it to Elements.java. Known: "
                                + BY_NAME.keySet());
                    }
                    return target;
                }

                public static By id(String shortId) {
                    return AppiumBy.id(APP_PACKAGE + ":id/" + shortId);
                }

                public static By text(String visibleText) {
                    return AppiumBy.androidUIAutomator("new UiSelector().text(\\"" + visibleText + "\\")");
                }

                private static void add(String name, By by, int index) {
                    BY_NAME.put(name, new Target(by, index));
                }
            }
            """;

    private static final String CUKE_ACTIONS = """
            package @PKG@;

            import io.appium.java_client.AppiumBy;
            import io.appium.java_client.android.AndroidDriver;
            import org.openqa.selenium.By;
            import org.openqa.selenium.StaleElementReferenceException;
            import org.openqa.selenium.TimeoutException;
            import org.openqa.selenium.WebElement;
            import org.openqa.selenium.support.ui.ExpectedConditions;
            import org.openqa.selenium.support.ui.WebDriverWait;
            import org.testng.Assert;

            import java.time.Duration;
            import java.util.List;

            /**
             * Reusable actions and checks for any screen. Every method waits for the element and retries while the
             * screen is still changing. "n" is which match to use when several elements match (1 = first).
             */
            public class MobileActions {

                private static final Duration WAIT = Duration.ofSeconds(20);

                private final AndroidDriver driver;

                public MobileActions(AndroidDriver driver) {
                    this.driver = driver;
                }

                private WebDriverWait waitIgnoringStale() {
                    WebDriverWait wait = new WebDriverWait(driver, WAIT);
                    wait.ignoring(StaleElementReferenceException.class);
                    return wait;
                }

                /** Waits until there are at least n matches and returns the n-th. */
                public WebElement find(By by, int n) {
                    return waitIgnoringStale().until(d -> {
                        List<WebElement> all = d.findElements(by);
                        return all.size() >= n ? all.get(n - 1) : null;
                    });
                }

                public void tap(By by, int n) {
                    waitIgnoringStale().until(d -> {
                        List<WebElement> all = d.findElements(by);
                        if (all.size() < n) return false;
                        WebElement target = all.get(n - 1);
                        if (!target.isDisplayed() || !target.isEnabled()) return false;
                        target.click();
                        return true;
                    });
                }

                public void tap(By by) {
                    tap(by, 1);
                }

                /** Clears the field and types the value. */
                public void type(By by, int n, String value) {
                    waitIgnoringStale().until(d -> {
                        List<WebElement> all = d.findElements(by);
                        if (all.size() < n) return false;
                        all.get(n - 1).clear();
                        all.get(n - 1).sendKeys(value);
                        return true;
                    });
                }

                public void type(By by, String value) {
                    type(by, 1, value);
                }

                public String textOf(By by, int n) {
                    return waitIgnoringStale().until(d -> {
                        List<WebElement> all = d.findElements(by);
                        return all.size() >= n ? all.get(n - 1).getText().trim() : null;
                    });
                }

                public String textOf(By by) {
                    return textOf(by, 1);
                }

                /** A price or amount as a number: "$ 49.99" becomes 49.99. */
                public double amountOf(By by, int n) {
                    return Double.parseDouble(textOf(by, n).replaceAll("[^0-9.]", ""));
                }

                /** How many elements match right now (for lists). */
                public int countOf(By by) {
                    return driver.findElements(by).size();
                }

                /** True if the n-th match becomes visible within the wait time. */
                public boolean isShown(By by, int n) {
                    try {
                        if (n == 1) {
                            new WebDriverWait(driver, WAIT).until(ExpectedConditions.visibilityOfElementLocated(by));
                            return true;
                        }
                        return find(by, n).isDisplayed();
                    } catch (Exception e) {
                        return false;
                    }
                }

                /** Fails unless the n-th match shows exactly this text (waits for it). */
                public void verifyText(By by, int n, String expected) {
                    String[] last = {""};
                    try {
                        waitIgnoringStale().until(d -> {
                            List<WebElement> all = d.findElements(by);
                            if (all.size() < n) return false;
                            last[0] = all.get(n - 1).getText().trim();
                            return last[0].equals(expected);
                        });
                    } catch (TimeoutException e) {
                        // reported by the assertion below
                    }
                    Assert.assertEquals(last[0], expected, "Text of " + by + (n > 1 ? " (match " + n + ")" : ""));
                }

                /** Fails unless the amount shown equals the expected number (e.g. a price). */
                public void verifyAmount(By by, int n, double expected) {
                    Assert.assertEquals(amountOf(by, n), expected, 0.001, "Amount shown by " + by);
                }

                public void verifyShown(By by, int n) {
                    Assert.assertTrue(isShown(by, n), by + " should be shown");
                }

                public void verifyNotShown(By by, int n) {
                    Assert.assertFalse(isShown(by, n), by + " should not be shown");
                }

                /** Scrolls the screen until this text is visible. */
                public void scrollToText(String visibleText) {
                    driver.findElement(AppiumBy.androidUIAutomator(
                            "new UiScrollable(new UiSelector().scrollable(true)).scrollIntoView(new UiSelector().text(\\""
                                    + visibleText + "\\"))"));
                }

                public void pressBack() {
                    driver.navigate().back();
                }

                public void hideKeyboardIfShown() {
                    try {
                        if (driver.isKeyboardShown()) driver.hideKeyboard();
                    } catch (Exception ignored) {
                        // no keyboard open
                    }
                }
            }
            """;

    private static final String CUKE_HOOKS = """
            package @PKG@;

            import io.appium.java_client.android.AndroidDriver;
            import io.appium.java_client.android.options.UiAutomator2Options;
            import io.cucumber.java.After;
            import io.cucumber.java.Before;
            import io.cucumber.java.Scenario;
            import org.openqa.selenium.OutputType;

            import java.net.URL;
            import java.time.Duration;
            import java.util.HashMap;
            import java.util.Map;

            /**
             * Opens the app before each scenario and closes it after. Settings come from -Dname=value on the command
             * line (or an environment variable with the same name):
             *   target      local (default) or perfecto
             *   appiumUrl   local Appium server, default http://127.0.0.1:4723
             *   app         local: path to the .apk / perfecto: the app in the repository, e.g. PRIVATE:app.apk
             *               (leave empty if the app is already installed)
             *   udid        local: a device id from "adb devices" (optional)
             *   cloudName   perfecto: the "mycompany" part of mycompany.perfectomobile.com
             *   model       perfecto: device model (optional)
             * The Perfecto token is read only from the PERFECTO_TOKEN environment variable.
             *
             * If your project already opens the driver in its own hooks, delete this class and make driver()
             * return your project's driver instead.
             */
            public class Hooks {

                private static final ThreadLocal<AndroidDriver> DRIVER = new ThreadLocal<>();

                public static AndroidDriver driver() {
                    AndroidDriver driver = DRIVER.get();
                    if (driver == null) throw new IllegalStateException("The app is not open: Hooks.openApp() did not run.");
                    return driver;
                }

                @Before("@recorded")
                public void openApp() throws Exception {
                    UiAutomator2Options options = new UiAutomator2Options()
                            .setAppPackage(Elements.APP_PACKAGE)
                            .setAppWaitActivity("*")
                            .setAutoGrantPermissions(true)
                            .setNewCommandTimeout(Duration.ofSeconds(120))
                            .setUiautomator2ServerLaunchTimeout(Duration.ofSeconds(120))
                            .setAdbExecTimeout(Duration.ofSeconds(60));
                    URL server;
                    if ("perfecto".equalsIgnoreCase(setting("target", "local"))) {
                        String token = System.getenv("PERFECTO_TOKEN");
                        if (token == null || token.isBlank()) throw new IllegalStateException("Set the PERFECTO_TOKEN environment variable.");
                        Map<String, Object> perfecto = new HashMap<>();
                        perfecto.put("securityToken", token);
                        perfecto.put("appPackage", Elements.APP_PACKAGE);
                        perfecto.put("autoInstrument", true);
                        perfecto.put("scriptName", "Test Buddy recorded scenario");
                        if (!setting("app", "").isEmpty()) perfecto.put("app", setting("app", ""));
                        if (!setting("model", "").isEmpty()) perfecto.put("model", setting("model", ""));
                        options.setCapability("perfecto:options", perfecto);
                        String cloud = setting("cloudName", "");
                        if (cloud.isEmpty()) throw new IllegalStateException("Set -DcloudName=yourcloud for Perfecto runs.");
                        String host = cloud.contains(".") ? cloud : cloud + ".perfectomobile.com";
                        server = new URL("https://" + host + "/nexperience/perfectomobile/wd/hub");
                    } else {
                        if (!setting("app", "").isEmpty()) options.setApp(setting("app", ""));
                        if (!setting("udid", "").isEmpty()) options.setUdid(setting("udid", ""));
                        server = new URL(setting("appiumUrl", "http://127.0.0.1:4723"));
                    }
                    DRIVER.set(new AndroidDriver(server, options));
                }

                @After("@recorded")
                public void closeApp(Scenario scenario) {
                    AndroidDriver driver = DRIVER.get();
                    if (driver == null) return;
                    try {
                        if (scenario.isFailed()) {
                            scenario.attach(driver.getScreenshotAs(OutputType.BYTES), "image/png", "screen at failure");
                        }
                    } finally {
                        driver.quit();
                        DRIVER.remove();
                    }
                }

                static String setting(String name, String fallback) {
                    String value = System.getProperty(name);
                    if (value == null || value.isBlank()) value = System.getenv(name);
                    return value == null || value.isBlank() ? fallback : value.trim();
                }
            }
            """;

    private static final String CUKE_STEPS = """
            package @PKG@;

            import io.cucumber.java.en.Given;
            import io.cucumber.java.en.Then;
            import io.cucumber.java.en.When;

            /**
             * Generic step definitions: they work for every element in Elements.java, so new scenarios need no new code.
             * If your project already has steps with the same wording, rename these (Cucumber refuses duplicates).
             */
            public class RecordedSteps {

                private MobileActions ui() {
                    return new MobileActions(Hooks.driver());
                }

                @Given("the app is open")
                public void theAppIsOpen() {
                    Hooks.driver(); // opened by Hooks before the scenario
                }

                @When("I tap {string}")
                public void iTap(String element) {
                    Elements.Target t = Elements.get(element);
                    ui().tap(t.by(), t.index());
                }

                @When("I enter {string} in {string}")
                public void iEnterIn(String value, String element) {
                    Elements.Target t = Elements.get(element);
                    ui().type(t.by(), t.index(), value);
                }

                @When("I enter the test password in {string}")
                public void iEnterTheTestPasswordIn(String element) {
                    String password = System.getenv("TEST_PASSWORD");
                    if (password == null || password.isEmpty()) {
                        throw new IllegalStateException("Set the TEST_PASSWORD environment variable to the test account's password.");
                    }
                    Elements.Target t = Elements.get(element);
                    ui().type(t.by(), t.index(), password);
                }

                @When("I hide the keyboard")
                public void iHideTheKeyboard() {
                    ui().hideKeyboardIfShown();
                }

                @When("I press Back")
                public void iPressBack() {
                    ui().pressBack();
                }

                @When("I scroll to {string}")
                public void iScrollTo(String visibleText) {
                    ui().scrollToText(visibleText);
                }

                @Then("I see {string} in {string}")
                public void iSeeIn(String expectedText, String element) {
                    Elements.Target t = Elements.get(element);
                    ui().verifyText(t.by(), t.index(), expectedText);
                }

                @Then("I see {string} is shown")
                public void iSeeIsShown(String element) {
                    Elements.Target t = Elements.get(element);
                    ui().verifyShown(t.by(), t.index());
                }

                @Then("I see {string} is not shown")
                public void iSeeIsNotShown(String element) {
                    Elements.Target t = Elements.get(element);
                    ui().verifyNotShown(t.by(), t.index());
                }

                @Then("I see the amount {double} in {string}")
                public void iSeeTheAmountIn(double expected, String element) {
                    Elements.Target t = Elements.get(element);
                    ui().verifyAmount(t.by(), t.index(), expected);
                }
            }
            """;

    private static final String CUKE_RUNNER = """
            package @PKG@;

            import io.cucumber.testng.AbstractTestNGCucumberTests;
            import io.cucumber.testng.CucumberOptions;

            /** Runs the recorded scenarios: mvn test -Dtest=RunRecordedTest (see HOW-TO-RUN.md). */
            @CucumberOptions(
                    features = "@FEATURES@",
                    glue = "@PKG@",
                    tags = "@recorded",
                    plugin = {"pretty", "html:target/cucumber-recorded.html"})
            public class RunRecordedTest extends AbstractTestNGCucumberTests {
            }
            """;

    private static final String CUKE_POM = """
            <!-- Add these inside <dependencies> in your pom.xml (skip the ones your project already has). -->

            <dependency>
                <groupId>io.cucumber</groupId>
                <artifactId>cucumber-java</artifactId>
                <version>8.1.0</version>
                <scope>test</scope>
            </dependency>
            <dependency>
                <groupId>io.cucumber</groupId>
                <artifactId>cucumber-testng</artifactId>
                <version>8.1.0</version>
                <scope>test</scope>
            </dependency>
            <dependency>
                <groupId>io.appium</groupId>
                <artifactId>java-client</artifactId>
                <version>11.1.0</version>
            </dependency>
            <dependency>
                <groupId>org.seleniumhq.selenium</groupId>
                <artifactId>selenium-support</artifactId>
                <version>4.54.0</version>
            </dependency>
            <dependency>
                <groupId>org.testng</groupId>
                <artifactId>testng</artifactId>
                <version>7.11.0</version>
                <scope>test</scope>
            </dependency>
            <!-- Cucumber 8 needs Jackson to write its HTML report (Cucumber 7 does not). -->
            <dependency>
                <groupId>com.fasterxml.jackson.core</groupId>
                <artifactId>jackson-databind</artifactId>
                <version>2.18.2</version>
                <scope>test</scope>
            </dependency>
            <dependency>
                <groupId>com.fasterxml.jackson.datatype</groupId>
                <artifactId>jackson-datatype-jdk8</artifactId>
                <version>2.18.2</version>
                <scope>test</scope>
            </dependency>

            <!-- If your project already uses Cucumber, keep ITS version for both cucumber artifacts,
                 and if it already has Jackson, skip the two Jackson entries. -->
            <!-- If your project's testng version is different, keep yours. -->
            """;

    private static final String CUKE_HOWTO = """
            # Run the recorded scenario in your project

            ## 1. Copy the files
            | File | Put it in your project at |
            |---|---|
            | `@FEATURE@` | the same path |
            | `Elements.java`, `MobileActions.java`, `Hooks.java`, `RecordedSteps.java`, `RunRecordedTest.java` | `src/test/java/@PKG_PATH@/` (package `@PKG@`) |
            | `pom-dependencies.xml` | add its dependencies to your `pom.xml` (skip ones you already have) |

            ## 2. Set the password (never in a file)
            ```powershell
            $env:TEST_PASSWORD = "<the test account's password>"
            ```
            (or set it once in "Edit environment variables for your account" and reopen the terminal / IDE)

            ## 3. Run
            Local emulator (start the emulator and `appium` first):
            ```powershell
            mvn test "-Dtest=RunRecordedTest" "-Dapp=C:/path/to/app.apk"
            ```
            Leave out `-Dapp` if the app is already installed. In IntelliJ you can also right-click
            `RunRecordedTest` > Run, or open the .feature file and click the green arrow next to the Scenario Outline.

            Perfecto (token in the PERFECTO_TOKEN environment variable):
            ```powershell
            mvn test "-Dtest=RunRecordedTest" "-Dtarget=perfecto" "-DcloudName=yourcloud" "-Dapp=PRIVATE:app.apk"
            ```

            If your pom runs a testng.xml, `-Dtest=RunRecordedTest` still runs just this runner.
            Report: `target/cucumber-recorded.html`.

            ## 4. Reuse it
            - More data: add rows to the Examples table.
            - New scenarios: write new Scenario Outlines with the same steps (`I tap`, `I enter ... in`, `I see ... in`,
              `I see ... is shown`, `I see ... is not shown`, `I see the amount ... in`, `I scroll to`, `I press Back`).
            - New elements: add one line to `Elements.java`, e.g. `add("Checkout", id("cartBt"), 1);`
            - Other checks in Java: use the methods in `MobileActions` (`textOf`, `amountOf`, `countOf`, `isShown`, ...).
            - Your project already opens the driver? Delete `Hooks.java` and make `Hooks.driver()` return your driver.
            - Your project already has steps with the same wording? Rename the steps in `RecordedSteps.java`.
            """;

    private static void openInEditor(Path file) {
        String os = System.getProperty("os.name", "").toLowerCase();
        try {
            if (os.contains("win")) {
                new ProcessBuilder("notepad.exe", file.toAbsolutePath().toString()).start();
            } else if (os.contains("mac")) {
                new ProcessBuilder("open", "-t", file.toAbsolutePath().toString()).start();
            } else {
                new ProcessBuilder("xdg-open", file.toAbsolutePath().toString()).start();
            }
            System.out.println("Opened in " + (os.contains("win") ? "Notepad" : "your text editor") + ".");
        } catch (IOException e) {
            System.out.println("Could not open an editor; open the file above yourself.");
        }
    }

    /** Java expression for a recorded locator, e.g. id("loginBtn") or find(id("titleTV"), 2) style. */
    private static String byCode(String locator) {
        int occurrence = 1;
        String loc = locator;
        int bar = loc.lastIndexOf('|');
        if (bar > 0 && loc.substring(bar + 1).matches("\\d+")) {
            occurrence = Integer.parseInt(loc.substring(bar + 1));
            loc = loc.substring(0, bar);
        }
        int eq = loc.indexOf('=');
        String kind = eq < 0 ? "" : loc.substring(0, eq).toLowerCase();
        String value = eq < 0 ? loc : loc.substring(eq + 1);
        String pkgPrefix = conf("appPackage", "") + ":id/";
        String by = switch (kind) {
            case "id" -> value.startsWith(pkgPrefix) || !value.contains(":id/")
                    ? "id(\"" + esc(value.startsWith(pkgPrefix) ? value.substring(pkgPrefix.length()) : value) + "\")"
                    : "AppiumBy.id(\"" + esc(value) + "\")";
            case "text" -> "text(\"" + esc(value) + "\")";
            case "textcontains" -> "AppiumBy.androidUIAutomator(\"new UiSelector().textContains(\\\"" + esc(esc(value)) + "\\\")\")";
            case "desc" -> "AppiumBy.accessibilityId(\"" + esc(value) + "\")";
            default -> "AppiumBy.xpath(\"" + esc(value) + "\")";
        };
        return occurrence > 1 ? by + ", " + occurrence : by;
    }

    /** A readable name for an element: its text, else its description, else its id. */
    private static String friendly(String locator, String element) {
        String text = between(element, "text=\"", "\"");
        if (!text.isEmpty() && !text.equals("***")) return "\"" + text + "\"";
        String desc = between(element, "desc=\"", "\"");
        if (!desc.isEmpty() && !desc.endsWith("...")) return "\"" + desc + "\""; // a cut-off description: use the id
        String loc = locator.replaceAll("\\|\\d+$", "");
        int eq = loc.indexOf('=');
        String value = eq < 0 ? loc : loc.substring(eq + 1);
        if (loc.startsWith("text=")) return "\"" + value + "\"";
        return element.startsWith("EditText") ? "the " + value + " field" : value;
    }

    private static String between(String s, String start, String end) {
        int a = s.indexOf(start);
        if (a < 0) return "";
        int b = s.indexOf(end, a + start.length());
        return b < 0 ? "" : s.substring(a + start.length(), b);
    }

    private static String methodName(String scenario) {
        String[] words = scenario.replaceAll("[^A-Za-z0-9 ]", " ").trim().split("\\s+");
        int count = Math.min(words.length, 12);
        List<String> filler = List.of("the", "a", "an", "on", "in", "and", "to", "of", "with", "for", "at");
        while (count > 1 && filler.contains(words[count - 1].toLowerCase())) count--; // don't end on "the"
        StringBuilder m = new StringBuilder();
        for (int k = 0; k < count; k++) {
            String w = words[k].toLowerCase();
            if (w.isEmpty()) continue;
            m.append(m.length() == 0 ? w : Character.toUpperCase(w.charAt(0)) + w.substring(1));
        }
        String name = m.length() == 0 ? "recordedScenario" : m.toString();
        return Character.isDigit(name.charAt(0)) ? "test" + name : name;
    }

    private static String esc(String s) {
        return s.replace("\\", "\\\\").replace("\"", "\\\"");
    }

    private static String nz(String s) {
        return s == null ? "" : s;
    }

    // ------------------------------------------------------------------ screen parsing

    private static final class Item {
        String cls, id, text, desc, locator;
        boolean clickable, password, checked;

        String describe() {
            StringBuilder s = new StringBuilder(cls);
            if (!id.isEmpty()) s.append(" id=").append(id);
            if (!text.isEmpty()) s.append(" text=\"").append(password ? "***" : clip(text)).append('"');
            if (!desc.isEmpty()) s.append(" desc=\"").append(clip(desc)).append('"');
            if (clickable) s.append(" [clickable]");
            if (checked) s.append(" [checked]");
            return s.toString();
        }
    }

    private static List<Item> parseScreen(String xml) throws Exception {
        DocumentBuilderFactory factory = DocumentBuilderFactory.newInstance();
        factory.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
        Document doc = factory.newDocumentBuilder().parse(new InputSource(new StringReader(xml)));
        NodeList all = doc.getElementsByTagName("*");

        // count every id / text in document order, so "|n" matches what findElements returns
        Map<String, Integer> idTotals = new HashMap<>();
        Map<String, Integer> textTotals = new HashMap<>();
        for (int i = 0; i < all.getLength(); i++) {
            Element e = (Element) all.item(i);
            String id = e.getAttribute("resource-id");
            String text = e.getAttribute("text");
            if (!id.isEmpty()) idTotals.merge(id, 1, Integer::sum);
            if (!text.isEmpty()) textTotals.merge(text, 1, Integer::sum);
        }
        Map<String, Integer> idSeen = new HashMap<>();
        Map<String, Integer> textSeen = new HashMap<>();
        String pkgPrefix = conf("appPackage", "") + ":id/";

        List<Item> items = new ArrayList<>();
        for (int i = 0; i < all.getLength(); i++) {
            Element e = (Element) all.item(i);
            String fullId = e.getAttribute("resource-id");
            String text = e.getAttribute("text");
            String desc = e.getAttribute("content-desc");
            int idIndex = fullId.isEmpty() ? 0 : idSeen.merge(fullId, 1, Integer::sum);
            int textIndex = text.isEmpty() ? 0 : textSeen.merge(text, 1, Integer::sum);
            if (e.getAttribute("displayed").equals("false")) continue;
            boolean clickable = e.getAttribute("clickable").equals("true");
            if (fullId.isEmpty() && text.isEmpty() && desc.isEmpty()) continue;
            if (fullId.startsWith("android:id/") && text.isEmpty() && !clickable) continue; // system layout
            String cls = e.getAttribute("class");
            boolean container = cls.endsWith("Layout") || cls.endsWith("ViewGroup") || cls.endsWith("ScrollView")
                    || cls.endsWith("RecyclerView") || cls.endsWith("ListView") || cls.endsWith("ViewPager");
            if (container && text.isEmpty() && !clickable && !showAll) continue; // layout boxes, not things to use

            Item it = new Item();
            it.cls = cls.substring(cls.lastIndexOf('.') + 1);
            it.id = fullId.startsWith(pkgPrefix) ? fullId.substring(pkgPrefix.length()) : fullId;
            it.text = text;
            it.desc = desc;
            it.clickable = clickable;
            it.password = e.getAttribute("password").equals("true");
            it.checked = e.getAttribute("checked").equals("true");

            if (!fullId.isEmpty() && idTotals.get(fullId) == 1) {
                it.locator = "id=" + it.id;
            } else if (!text.isEmpty() && !it.password && textTotals.get(text) == 1) {
                it.locator = "text=" + text;
            } else if (!fullId.isEmpty()) {
                it.locator = "id=" + it.id + "|" + idIndex;
            } else if (!text.isEmpty() && !it.password) {
                it.locator = "text=" + text + "|" + textIndex;
            } else if (!desc.isEmpty()) {
                it.locator = "desc=" + desc;
            } else {
                continue;
            }
            items.add(it);
        }
        return items;
    }

    // ------------------------------------------------------------------ finding elements

    private record Target(String locator, String description) {}

    /** A number from the last screen list, or a locator typed directly. */
    private static Target resolve(String arg) throws IOException {
        if (arg.matches("\\d+")) {
            Path tsv = workDir.resolve("last-screen.tsv");
            if (!Files.exists(tsv)) throw new LiveError("Run 'screen' first to get element numbers.");
            for (String line : Files.readAllLines(tsv, StandardCharsets.UTF_8)) {
                String[] parts = line.split("\t", 3);
                if (parts[0].equals(arg)) return new Target(parts[1], parts.length > 2 ? parts[2] : "");
            }
            throw new LiveError("No element " + arg + " on the last screen list. Run 'screen' again.");
        }
        String description = "";
        Path tsv = workDir.resolve("last-screen.tsv");
        if (Files.exists(tsv)) {
            for (String line : Files.readAllLines(tsv, StandardCharsets.UTF_8)) {
                String[] parts = line.split("\t", 3);
                if (parts.length > 2 && parts[1].equals(arg)) description = parts[2];
            }
        }
        return new Target(arg, description);
    }

    private static String find(String locator) throws Exception {
        int occurrence = 1;
        String loc = locator;
        int bar = loc.lastIndexOf('|');
        if (bar > 0 && loc.substring(bar + 1).matches("\\d+")) {
            occurrence = Integer.parseInt(loc.substring(bar + 1));
            loc = loc.substring(0, bar);
        }
        int eq = loc.indexOf('=');
        if (eq < 0) throw new LiveError("Locator must look like id=..., text=..., desc=..., xpath=... (or a number from 'screen').");
        String kind = loc.substring(0, eq).trim().toLowerCase();
        String value = loc.substring(eq + 1);
        return switch (kind) {
            case "id" -> findWith("id", value.contains(":id/") ? value : conf("appPackage", "") + ":id/" + value, occurrence);
            case "text" -> findWith("-android uiautomator", "new UiSelector().text(" + javaString(value) + ")", occurrence);
            case "textcontains" -> findWith("-android uiautomator", "new UiSelector().textContains(" + javaString(value) + ")", occurrence);
            case "desc" -> findWith("accessibility id", value, occurrence);
            case "xpath" -> findWith("xpath", value, occurrence);
            default -> throw new LiveError("Unknown locator type '" + kind + "'. Use id, text, textcontains, desc or xpath.");
        };
    }

    private static String findWith(String using, String value, int occurrence) throws Exception {
        long deadline = System.currentTimeMillis() + FIND_TIMEOUT_MS;
        while (true) {
            Object found = session("POST", "/elements", Map.of("using", using, "value", value));
            if (found instanceof List<?> list && list.size() >= occurrence) {
                Map<?, ?> element = (Map<?, ?>) list.get(occurrence - 1);
                Object id = element.get(ELEMENT_KEY);
                return str(id != null ? id : element.get("ELEMENT"));
            }
            if (System.currentTimeMillis() > deadline) {
                throw new LiveError("Not found after " + FIND_TIMEOUT_MS / 1000 + "s: " + using + " " + value
                        + (occurrence > 1 ? " (match " + occurrence + ")" : "") + ". Run 'screen' to see what is there.");
            }
            Thread.sleep(500);
        }
    }

    // ------------------------------------------------------------------ recording

    private static void record(String action, String locator, String value, String element, String result)
            throws IOException {
        int step = Integer.parseInt(SESSION.getProperty("step", "0")) + 1;
        SESSION.setProperty("step", String.valueOf(step));
        saveSession();
        String row = "| " + step + " | " + action + " | " + cell(locator) + " | " + cell(value) + " | "
                + cell(element) + " | " + cell(result) + " |\n";
        Files.writeString(workDir.resolve("actions.md"), row, StandardCharsets.UTF_8,
                StandardOpenOption.CREATE, StandardOpenOption.APPEND);
        // the same row, machine-readable, for the 'code' command
        String tsvRow = String.join("\t", field(action), field(locator), field(value), field(result), field(element)) + "\n";
        Files.writeString(workDir.resolve("actions.tsv"), tsvRow, StandardCharsets.UTF_8,
                StandardOpenOption.CREATE, StandardOpenOption.APPEND);
    }

    private static String field(String s) {
        return s == null ? "" : scrub(s).replace("\t", " ").replace("\r", " ").replace("\n", " ");
    }

    private static String cell(String s) {
        return s == null ? "" : scrub(s).replace("|", "\\|").replace("\n", " ");
    }

    // ------------------------------------------------------------------ HTTP / WebDriver

    private static Object session(String method, String path, Object body) throws Exception {
        return request(method, SESSION.getProperty("server") + "/session/" + SESSION.getProperty("sessionId") + path,
                body, Duration.ofSeconds(120));
    }

    private static Object request(String method, String url, Object body, Duration timeout) throws Exception {
        HttpRequest.Builder builder = HttpRequest.newBuilder(URI.create(url)).timeout(timeout)
                .header("Content-Type", "application/json; charset=utf-8");
        if (body == null) {
            builder.method(method, HttpRequest.BodyPublishers.noBody());
        } else {
            builder.method(method, HttpRequest.BodyPublishers.ofString(Json.write(body), StandardCharsets.UTF_8));
        }
        HttpResponse<String> response;
        try {
            response = HTTP.send(builder.build(), HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
        } catch (java.net.ConnectException e) {
            throw new LiveError("Cannot reach " + hostOf(url) + ". Is Appium running (local) or is the network up (Perfecto)?");
        }
        Object parsed;
        try {
            parsed = Json.parse(response.body());
        } catch (Exception e) {
            throw new LiveError("HTTP " + response.statusCode() + " from " + hostOf(url) + ": " + clip(response.body()));
        }
        Object value = parsed instanceof Map<?, ?> m ? m.get("value") : null;
        if (response.statusCode() >= 400 || (value instanceof Map<?, ?> v && v.containsKey("error"))) {
            String message = value instanceof Map<?, ?> v ? str(v.get("message")) : response.body();
            if (message.contains("invalid session id") || message.contains("session is either terminated")) {
                throw new LiveError("The session has ended (idle too long or closed). Run 'stop', then 'start'.");
            }
            throw new LiveError(firstLine(message));
        }
        return value;
    }

    // ------------------------------------------------------------------ config and session files

    private static void loadConfig() throws IOException {
        String env = System.getenv("LIVE_CONFIG");
        List<Path> candidates = new ArrayList<>();
        if (env != null && !env.isBlank()) candidates.add(Path.of(env));
        candidates.add(Path.of("live.properties"));
        candidates.add(Path.of("live-mode", "live.properties"));
        candidates.add(Path.of("..", "live-mode", "live.properties"));
        for (Path p : candidates) {
            if (Files.isRegularFile(p)) {
                configFile = p.toAbsolutePath();
                try (InputStream in = Files.newInputStream(p)) {
                    CONFIG.load(in);
                }
                workDir = configFile.getParent().resolve("live-session");
                Files.createDirectories(workDir);
                return;
            }
        }
        throw new LiveError("live.properties not found. Copy live.properties.example to live.properties, "
                + "fill it in, and run from that folder (or set LIVE_CONFIG to its path).");
    }

    private static boolean loadSession() throws IOException {
        Path file = workDir.resolve("session.properties");
        if (!Files.exists(file)) return false;
        try (InputStream in = Files.newInputStream(file)) {
            SESSION.load(in);
        }
        return true;
    }

    private static void needSession() throws IOException {
        if (!loadSession()) throw new LiveError("No open session. Run: java LiveDevice.java start");
    }

    private static void saveSession() throws IOException {
        try (var out = Files.newOutputStream(workDir.resolve("session.properties"))) {
            SESSION.store(out, "Test Buddy live session (no secrets in here)");
        }
    }

    private static String conf(String key, String fallback) {
        String v = CONFIG.getProperty(key);
        return v == null || v.trim().isEmpty() ? fallback : v.trim();
    }

    private static String required(String key) {
        String v = conf(key, "");
        if (v.isEmpty()) throw new LiveError(key + " is empty in " + configFile);
        return v;
    }

    private static String token() {
        String t = System.getenv("PERFECTO_TOKEN");
        if (t == null || t.isBlank()) {
            throw new LiveError("PERFECTO_TOKEN environment variable is not set (set it for your user account, "
                    + "then reopen the terminal/IDE).");
        }
        return t.trim();
    }

    /** Never let the token reach the screen or the recording. */
    private static String scrub(String s) {
        String t = System.getenv("PERFECTO_TOKEN");
        if (s == null) return "";
        return (t == null || t.isBlank()) ? s : s.replace(t.trim(), "***");
    }

    // ------------------------------------------------------------------ small helpers

    private static void putIfSet(Map<String, Object> map, String key, String value) {
        if (value != null && !value.isEmpty()) map.put(key, value);
    }

    private static String str(Object o) {
        return o == null ? "" : String.valueOf(o);
    }

    private static String clip(String s) {
        String one = s.replace("\n", " ");
        return one.length() > 60 ? one.substring(0, 57) + "..." : one;
    }

    private static String firstLine(String s) {
        String line = s.strip().split("\\R", 2)[0];
        return line.length() > 300 ? line.substring(0, 297) + "..." : line;
    }

    private static String trimSlash(String s) {
        return s.endsWith("/") ? s.substring(0, s.length() - 1) : s;
    }

    private static String hostOf(String url) {
        try {
            return URI.create(url).getHost();
        } catch (Exception e) {
            return "the server";
        }
    }

    private static String javaString(String s) {
        return "\"" + s.replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
    }

    private static void usage() {
        System.out.println("""
                Test Buddy live mode: drive the app one action at a time and record it.

                  java LiveDevice.java start                    open the app (settings: live.properties)
                  java LiveDevice.java screen [--all]           list elements on screen + screenshot
                                                                (--all also lists layout containers)
                  java LiveDevice.java tap <n | locator>        tap element n from the list, or id=..., text=...
                  java LiveDevice.java type [--hide] <n | locator> <text | config:KEY | env:VAR>
                  java LiveDevice.java check <n | locator> [expected text]
                  java LiveDevice.java scroll <text>            scroll until the text is visible
                  java LiveDevice.java back | hide-keyboard
                  java LiveDevice.java note <text>              add a note to the recording
                  java LiveDevice.java log                      show the recording
                  java LiveDevice.java stop                     close the session, free the device, write the code
                  java LiveDevice.java code [--no-open]         write the code from the recording again
                                                                (RecordedTest.java, opened in Notepad)

                Locators: id=..., text=..., textcontains=..., desc=..., xpath=...  (add |2 for the 2nd match)
                """);
    }

    private static final class LiveError extends RuntimeException {
        LiveError(String message) {
            super(message);
        }
    }

    // ------------------------------------------------------------------ minimal JSON

    private static final class Json {
        private final String s;
        private int i;

        private Json(String s) {
            this.s = s;
        }

        static Object parse(String text) {
            Json p = new Json(text);
            p.ws();
            Object v = p.value();
            p.ws();
            if (p.i != p.s.length()) throw new IllegalArgumentException("Trailing JSON");
            return v;
        }

        private void ws() {
            while (i < s.length() && Character.isWhitespace(s.charAt(i))) i++;
        }

        private Object value() {
            ws();
            char c = s.charAt(i);
            if (c == '{') return object();
            if (c == '[') return array();
            if (c == '"') return string();
            if (s.startsWith("true", i)) { i += 4; return Boolean.TRUE; }
            if (s.startsWith("false", i)) { i += 5; return Boolean.FALSE; }
            if (s.startsWith("null", i)) { i += 4; return null; }
            return number();
        }

        private Map<String, Object> object() {
            Map<String, Object> m = new LinkedHashMap<>();
            i++;
            ws();
            if (s.charAt(i) == '}') { i++; return m; }
            while (true) {
                ws();
                String key = string();
                ws();
                i++; // :
                m.put(key, value());
                ws();
                if (s.charAt(i++) == '}') return m;
            }
        }

        private List<Object> array() {
            List<Object> list = new ArrayList<>();
            i++;
            ws();
            if (s.charAt(i) == ']') { i++; return list; }
            while (true) {
                list.add(value());
                ws();
                if (s.charAt(i++) == ']') return list;
            }
        }

        private String string() {
            StringBuilder b = new StringBuilder();
            i++;
            while (true) {
                char c = s.charAt(i++);
                if (c == '"') return b.toString();
                if (c != '\\') { b.append(c); continue; }
                char e = s.charAt(i++);
                switch (e) {
                    case 'n' -> b.append('\n');
                    case 't' -> b.append('\t');
                    case 'r' -> b.append('\r');
                    case 'b' -> b.append('\b');
                    case 'f' -> b.append('\f');
                    case 'u' -> { b.append((char) Integer.parseInt(s.substring(i, i + 4), 16)); i += 4; }
                    default -> b.append(e);
                }
            }
        }

        private Object number() {
            int start = i;
            while (i < s.length() && "+-0123456789.eE".indexOf(s.charAt(i)) >= 0) i++;
            if (start == i) throw new IllegalArgumentException("Bad JSON at " + i);
            return Double.parseDouble(s.substring(start, i));
        }

        static String write(Object o) {
            StringBuilder b = new StringBuilder();
            write(o, b);
            return b.toString();
        }

        private static void write(Object o, StringBuilder b) {
            if (o == null) {
                b.append("null");
            } else if (o instanceof String str) {
                b.append('"');
                for (char c : str.toCharArray()) {
                    switch (c) {
                        case '"' -> b.append("\\\"");
                        case '\\' -> b.append("\\\\");
                        case '\n' -> b.append("\\n");
                        case '\r' -> b.append("\\r");
                        case '\t' -> b.append("\\t");
                        default -> {
                            if (c < 0x20) b.append(String.format("\\u%04x", (int) c));
                            else b.append(c);
                        }
                    }
                }
                b.append('"');
            } else if (o instanceof Map<?, ?> map) {
                b.append('{');
                boolean first = true;
                for (Map.Entry<?, ?> e : map.entrySet()) {
                    if (!first) b.append(',');
                    first = false;
                    write(String.valueOf(e.getKey()), b);
                    b.append(':');
                    write(e.getValue(), b);
                }
                b.append('}');
            } else if (o instanceof List<?> list) {
                b.append('[');
                for (int k = 0; k < list.size(); k++) {
                    if (k > 0) b.append(',');
                    write(list.get(k), b);
                }
                b.append(']');
            } else {
                b.append(o); // numbers and booleans
            }
        }
    }
}

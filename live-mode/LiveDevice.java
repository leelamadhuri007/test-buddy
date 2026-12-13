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
 * Test Buddy live mode: drive an Android or iOS app on a real device, one action at a time, and record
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
 *                                       the recording as code (TestNG test + Cucumber package) and open it in Notepad
 *   java LiveDevice.java code           write the code again (code --no-open: don't open Notepad)
 *
 * Locators: id=..., text=..., textcontains=..., desc=... (content-desc), xpath=...
 * iOS (platform=ios in live.properties): id = accessibility identifier (name), text = label, desc = accessibility id.
 *   java LiveDevice.java parse <screen.xml>  list the elements of a saved screen (no device needed)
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
            String command = args[0];
            if (!command.equals("parse")) loadConfig();   // parse reads a saved screen: no settings needed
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
                case "parse" -> parseFile(rest);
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
        caps.put("appium:newCommandTimeout", Integer.parseInt(conf("idleTimeoutSeconds", "900")));
        if (ios()) {
            caps.put("platformName", "iOS");
            caps.put("appium:automationName", "XCUITest");
            if (!conf("bundleId", "").isEmpty()) caps.put("appium:bundleId", conf("bundleId", ""));
            caps.put("appium:autoAcceptAlerts", conf("autoAcceptAlerts", "false").equalsIgnoreCase("true"));
        } else {
            caps.put("platformName", "Android");
            caps.put("appium:automationName", "UiAutomator2");
            if (!conf("appPackage", "").isEmpty()) caps.put("appium:appPackage", conf("appPackage", ""));
            if (!conf("appActivity", "").isEmpty()) caps.put("appium:appActivity", conf("appActivity", ""));
            // Accept whatever screen the app opens on: many apps show a splash activity that hands over to another one,
            // and Appium would otherwise fail with "activity never started".
            caps.put("appium:appWaitActivity", conf("appWaitActivity", "*"));
            caps.put("appium:appWaitDuration", 60_000);
            caps.put("appium:autoGrantPermissions", true);
        }

        if (target.equals("perfecto")) {
            String cloud = required("cloudName");
            String host = cloud.contains(".") ? cloud : cloud + ".perfectomobile.com";
            server = "https://" + host + "/nexperience/perfectomobile/wd/hub";
            Map<String, Object> perfecto = new LinkedHashMap<>();
            perfecto.put("securityToken", token());
            perfecto.put("scriptName", "Test Buddy live session");
            perfecto.put("autoInstrument", true);
            putIfSet(perfecto, "app", conf("app", ""));
            if (ios()) putIfSet(perfecto, "bundleId", conf("bundleId", ""));
            else putIfSet(perfecto, "appPackage", conf("appPackage", ""));
            putIfSet(perfecto, "model", conf("model", ""));
            putIfSet(perfecto, "deviceName", conf("deviceName", ""));
            putIfSet(perfecto, "platformVersion", conf("platformVersion", ""));
            if (!perfecto.containsKey("model") && !perfecto.containsKey("deviceName")
                    && !perfecto.containsKey("platformVersion")) {
                // nothing chosen: any version, so Perfecto takes whichever device of this platform is free
                // (left empty, Perfecto only looks for devices on the newest Android version)
                perfecto.put("platformVersion", ".*");
            }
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
            if (!ios()) caps.put("appium:uiautomator2ServerLaunchTimeout", 120_000);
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
        for (String name : new String[] {"actions.md", "actions.tsv"}) {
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
                + (ios() ? "- Platform: iOS\n- Bundle id: " + conf("bundleId", "(not set)")
                         : "- App package: " + conf("appPackage", "(not set)")) + "\n\n"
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
        if (ios()) {
            String predicate = "label == " + javaString(text);
            try {
                session("POST", "/execute/sync", Map.of("script", "mobile: scroll",
                        "args", List.of(Map.of("predicateString", predicate))));
            } catch (LiveError e) {
                // some apps/screens do not scroll this way: fall through to the visibility check below
            }
            findWith("-ios predicate string", predicate, 1);
            record("scroll", "text=" + text, "", "", "ok");
            System.out.println("Scrolled to \"" + text + "\"");
            return;
        }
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
        if (ios()) {
            System.out.println("(iOS: no generic code package is written; write the steps from the recording.)");
        } else if (Files.exists(workDir.resolve("actions.tsv"))) {
            generateCode(conf("openCodeInNotepad", "true").equalsIgnoreCase("true"));
        }
    }

    // ------------------------------------------------------------------ code from the recording

    private static void code(String[] args) throws Exception {
        boolean open = !(args.length > 0 && args[0].equals("--no-open"));
        generateCode(open);
    }

    /**
     * Turns actions.tsv into a plain Appium + TestNG test class (named after the scenario, in live-session/java/) and
     * a Cucumber package (live-session/cucumber/ and PASTE-ME.txt), and opens PASTE-ME.txt in Notepad.
     * The code is written the way a person would write it: readable names, no generator comments.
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
        if (scenario.isEmpty()) scenario = "mobile scenario";
        String method = methodName(scenario);
        String className = className(scenario, method);
        String pkg = conf("appPackage", "");

        Map<String, String> locatorNames = new LinkedHashMap<>(); // recorded locator -> constant name
        Map<String, String> locatorDecls = new LinkedHashMap<>(); // constant name -> By expression
        Map<String, String> data = new LinkedHashMap<>();         // constant name -> Java literal
        boolean needsPassword = false;
        StringBuilder body = new StringBuilder();
        boolean noteSeen = false, lastWasCheck = false;

        for (String[] r : rows) {
            String action = r[0], loc = nz(r[1]), value = nz(r[2]), result = nz(r[3]), element = nz(r[4]);
            boolean hidden = value.startsWith("(hidden");
            if (action.equals("note")) {
                if (noteSeen || !value.equals(firstNote)) {
                    if (lastWasCheck) body.append("\n");
                    body.append("        // ").append(value).append("\n");
                    lastWasCheck = false;
                }
                noteSeen = true;
                continue;
            }
            if (!List.of("tap", "type", "hide-keyboard", "back", "scroll", "check").contains(action)) continue;
            boolean isCheck = action.equals("check");
            if (lastWasCheck && !isCheck) body.append("\n");
            String ref = loc.isEmpty() || action.equals("scroll") ? "" : locatorRef(loc, element, locatorNames, locatorDecls, data);
            switch (action) {
                case "tap" -> body.append("        tap(").append(ref).append(");\n");
                case "type" -> {
                    String dataName = hidden ? "TEST_PASSWORD"
                            : dataConstant(data, locatorDecls, inputName(loc).toUpperCase().replace(' ', '_'), "\"" + esc(value) + "\"");
                    needsPassword |= hidden;
                    body.append("        type(").append(ref).append(", ").append(dataName).append(");\n");
                }
                case "hide-keyboard" -> body.append("        hideKeyboardIfShown();\n");
                case "back" -> body.append("        pressBack();\n");
                case "scroll" -> {
                    String text = loc.startsWith("text=") ? loc.substring(5) : loc;
                    String c = dataConstant(data, locatorDecls, upperSnake(text), "\"" + esc(text) + "\"");
                    body.append("        scrollToText(").append(c).append(");\n");
                }
                case "check" -> {
                    if (result.startsWith("FAIL")) {
                        body.append("        // fails at the moment: ").append(result.replaceFirst("^FAIL:\\s*", "")).append("\n");
                    }
                    if (value.isEmpty()) {
                        body.append("        verifyShown(").append(ref).append(");\n");
                    } else {
                        String c = dataConstant(data, locatorDecls, expectedName(loc, value, true), "\"" + esc(value) + "\"");
                        body.append("        verifyText(").append(ref).append(", ").append(c).append(");\n");
                    }
                }
                default -> { }
            }
            lastWasCheck = isCheck;
        }

        String generated = LocalDateTime.now().format(DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm"));
        Path pasteMe = generateCucumber(rows, scenario, method, generated);
        Path plan = writePlan(rows, scenario, pkg);

        StringBuilder out = new StringBuilder();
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
           .append("public class ").append(className).append(" {\n\n")
           .append("    private static final String APP_PACKAGE = \"").append(esc(pkg)).append("\";\n")
           .append("    private static final Duration TIMEOUT = Duration.ofSeconds(20);\n\n");
        if (needsPassword) {
            out.append("    private static final String TEST_PASSWORD = System.getenv(\"TEST_PASSWORD\");\n");
        }
        for (Map.Entry<String, String> d : data.entrySet()) {
            out.append("    private static final String ").append(d.getKey()).append(" = ").append(d.getValue()).append(";\n");
        }
        out.append("\n");
        for (Map.Entry<String, String> l : locatorDecls.entrySet()) {
            out.append("    private static final By ").append(l.getKey()).append(" = ").append(l.getValue()).append(";\n");
        }
        out.append("\n")
           .append("    protected AndroidDriver driver; // set up by your base test\n\n")
           .append("    @Test(description = \"").append(esc(capitalize(scenario))).append("\")\n")
           .append("    public void ").append(method).append("() {\n")
           .append(body)
           .append("    }\n")
           .append(REUSABLE_ACTIONS)
           .append("}\n");

        Path javaDir = workDir.resolve("java");
        Files.createDirectories(javaDir);
        try (var old = Files.list(javaDir)) {
            for (Path p : old.toList()) {
                try {
                    Files.delete(p);
                } catch (IOException ignored) {
                    // an open file: a new one is written next to it
                }
            }
        }
        Path file = javaDir.resolve(className + ".java");
        Files.writeString(file, scrub(out.toString()), StandardCharsets.UTF_8);
        System.out.println("TestNG test: " + file.toAbsolutePath());
        System.out.println("Cucumber package (feature, steps, actions, hooks, runner): "
                + workDir.resolve("cucumber").toAbsolutePath());
        System.out.println("Everything in one file: " + pasteMe.toAbsolutePath());
        System.out.println("Test Buddy plan: " + plan.toAbsolutePath());
        System.out.println("  In your team's Cucumber wording: testbuddy export \"" + plan.toAbsolutePath()
                + "\" --to cucumber-java --style your-style.json   (see LIVE-MODE.md)");
        if (open) openInEditor(pasteMe);
    }

    /**
     * The recording as a Test Buddy plan (live-session/plan.json): Test Buddy runs it, and its Cucumber export
     * writes it in any step style (built in, or the team's own style file). The password is never written: a
     * hidden value becomes env:TEST_PASSWORD.
     */
    private static Path writePlan(List<String[]> rows, String scenario, String pkg) throws IOException {
        List<String> steps = new ArrayList<>();
        String note = "";
        for (String[] r : rows) {
            String action = r[0], loc = nz(r[1]), value = nz(r[2]);
            if (action.equals("note")) {
                note = value.replaceFirst("(?i)^scenario:\\s*", "").trim();
                continue;
            }
            StringBuilder s = new StringBuilder("    {");
            switch (action) {
                case "tap" -> s.append("\"action\": \"tap\", \"target\": ").append(jsonStr(loc));
                case "type" -> s.append("\"action\": \"type\", \"target\": ").append(jsonStr(loc)).append(", \"value\": ")
                        .append(jsonStr(value.startsWith("(hidden") ? "env:TEST_PASSWORD" : value));
                case "hide-keyboard" -> s.append("\"action\": \"hide_keyboard\"");
                case "back" -> s.append("\"action\": \"back\"");
                case "scroll" -> s.append("\"action\": \"scroll_to\", \"target\": ")
                        .append(jsonStr(loc.startsWith("text=") ? loc.substring(5) : loc));
                case "check" -> {
                    s.append("\"action\": \"check\", \"target\": ").append(jsonStr(loc));
                    if (!value.isEmpty()) s.append(", \"value\": ").append(jsonStr(value));
                }
                default -> {
                    continue;
                }
            }
            if (!note.isEmpty() && !note.equalsIgnoreCase(scenario)) s.append(", \"description\": ").append(jsonStr(note));
            note = "";
            steps.add(s.append("}").toString());
        }
        String json = "{\n  \"name\": " + jsonStr(capitalize(scenario)) + ",\n  \"platform\": \"android\",\n"
                + "  \"app\": {\"package\": " + jsonStr(pkg) + "},\n  \"steps\": [\n" + String.join(",\n", steps) + "\n  ]\n}\n";
        Path file = workDir.resolve("plan.json");
        Files.writeString(file, json, StandardCharsets.UTF_8);
        return file;
    }

    private static String jsonStr(String s) {
        StringBuilder b = new StringBuilder("\"");
        for (char c : s.toCharArray()) {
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
        return b.append('"').toString();
    }

    // ------------------------------------------------------------------ readable names

    private static final Map<String, String> ABBREVIATIONS = Map.ofEntries(
            Map.entry("des", "descending"), Map.entry("desc", "descending"), Map.entry("asc", "ascending"),
            Map.entry("no", "quantity"), Map.entry("qty", "quantity"), Map.entry("pwd", "password"),
            Map.entry("msg", "message"), Map.entry("img", "image"), Map.entry("num", "number"),
            Map.entry("btn", "button"), Map.entry("lbl", "label"), Map.entry("txt", "text"));

    private static final java.util.Set<String> TYPE_SUFFIXES = java.util.Set.of(
            "tv", "iv", "et", "bt", "btn", "rl", "ll", "cl", "fl", "cv", "rv", "sv", "lbl", "txt", "img", "ib",
            "view", "layout", "container");

    /** The words of a resource id without its widget suffix: priceDesCL -> [price, descending]. */
    private static List<String> idWords(String id) {
        String spaced = id.replaceAll("([a-z0-9])([A-Z])", "$1 $2").replaceAll("([A-Z]+)([A-Z][a-z])", "$1 $2")
                .replaceAll("[^A-Za-z0-9]+", " ").trim().toLowerCase();
        List<String> words = new ArrayList<>(spaced.isEmpty() ? List.of() : List.of(spaced.split("\\s+")));
        while (words.size() > 1 && TYPE_SUFFIXES.contains(words.get(words.size() - 1))) words.remove(words.size() - 1);
        words.replaceAll(w -> ABBREVIATIONS.getOrDefault(w, w));
        if (words.isEmpty()) words.add("element");
        return words;
    }

    /** What kind of thing the element is, from its widget class: field, button, icon, image, label. */
    private static String role(String element, List<String> words) {
        String cls = element.isBlank() ? "" : element.trim().split("\\s+")[0];
        boolean clickable = element.contains("[clickable]");
        if (cls.contains("EditText")) return "field";
        if (cls.contains("CheckBox")) return "checkbox";
        if (cls.contains("Switch")) return "switch";
        if (cls.contains("Button")) return "button";
        if (cls.contains("ImageView")) {
            boolean picture = words.stream().anyMatch(w -> List.of("product", "item", "photo", "picture", "image",
                    "avatar", "logo", "banner", "thumbnail").contains(w));
            return picture || !clickable ? "image" : "icon";
        }
        if (cls.contains("TextView")) return clickable ? "button" : "label";
        return clickable ? "button" : "element";
    }

    /** A short visible label a person would use as the element's name ("Login", "View cart"). */
    private static boolean usableLabel(String s, int maxWords) {
        if (s.isBlank() || s.equals("***") || s.endsWith("...") || s.length() > 30) return false;
        if (!s.matches(".*[A-Za-z].*") || s.matches(".*\\d.*")) return false;
        if (s.toLowerCase().matches("^(tap|click|shows|displays|press|this|it) .*")) return false;
        return s.trim().split("\\s+").length <= maxWords;
    }

    private static String locatorKind(String locator) {
        String plain = locator.replaceAll("\\|\\d+$", "");
        return plain.contains("=") ? plain.substring(0, plain.indexOf('=')).toLowerCase() : "";
    }

    private static String locatorValue(String locator) {
        String plain = locator.replaceAll("\\|\\d+$", "");
        return plain.contains("=") ? plain.substring(plain.indexOf('=') + 1) : plain;
    }

    /** Words naming the element plus its role, e.g. [add, to, cart, button] or [price, label]. */
    private static List<String> elementWords(String locator, String element) {
        String kind = locatorKind(locator);
        List<String> words;
        String text = between(element, "text=\"", "\"");
        if (kind.startsWith("text")) {
            words = new ArrayList<>(List.of(locatorValue(locator).toLowerCase().split("[^a-z0-9]+")));
        } else if (element.contains("[clickable]") && !element.startsWith("EditText") && usableLabel(text, 3)) {
            words = new ArrayList<>(List.of(text.toLowerCase().split("[^a-z0-9]+")));
        } else if (kind.equals("id")) {
            words = idWords(idName(locator));
        } else if (kind.equals("desc")) {
            words = new ArrayList<>(List.of(locatorValue(locator).toLowerCase().split("[^a-z0-9]+")));
        } else {
            words = new ArrayList<>(List.of("element"));
        }
        words.removeIf(String::isEmpty);
        String role = role(element, words);
        if (!role.equals("element") && !words.get(words.size() - 1).equals(role)) words.add(role);
        return words;
    }

    /** The name used in Gherkin steps: the visible label for things you tap, else "price label", "name field". */
    private static String stepName(String locator, String element, boolean tapped) {
        if (tapped) {
            if (locatorKind(locator).startsWith("text")) return locatorValue(locator);
            String text = between(element, "text=\"", "\"");
            String desc = between(element, "desc=\"", "\"");
            if (!element.startsWith("EditText") && usableLabel(text, 4)) return text;
            if (!element.startsWith("EditText") && usableLabel(desc, 4)) return desc;
        }
        return String.join(" ", elementWords(locator, element));
    }

    /** "username" for a login-like field, else the field's words: nameET -> username, searchET -> search. */
    private static String inputName(String locator) {
        List<String> words = idWords(idName(locator));
        String joined = String.join(" ", words);
        if (joined.matches(".*\\b(user|username|name|email|mail|login)\\b.*") && !joined.contains("password")) {
            return "username";
        }
        return joined;
    }

    /**
     * Name for an expected value: a short text is named after itself (PRODUCTS, MY_CART), a number or price after
     * the element showing it (CART_COUNT, TOTAL_PRICE). upper = constant style, else Examples column words.
     */
    private static String expectedName(String locator, String value, boolean upper) {
        List<String> words = idWords(idName(locator));
        String text = value.trim();
        if (upper && text.matches("[A-Za-z][A-Za-z '&-]{0,39}") && text.split("\\s+").length <= 5) {
            return upperSnake(text);
        }
        List<String> name = new ArrayList<>(words);
        String last = name.get(name.size() - 1);
        boolean price = text.matches(".*[$€£₹].*|.*\\d+[.,]\\d{2}\\b.*");
        if (price && !List.of("price", "total", "amount", "cost", "subtotal").contains(last)) name.add("price");
        else if (text.matches("\\d+") && !List.of("quantity", "count", "number", "total").contains(last)) name.add("count");
        return upper ? upperSnake(String.join(" ", name)) : camel(name);
    }

    private static String camel(List<String> words) {
        StringBuilder s = new StringBuilder();
        for (String w : words) {
            if (w.isEmpty()) continue;
            s.append(s.length() == 0 ? w.toLowerCase() : Character.toUpperCase(w.charAt(0)) + w.substring(1).toLowerCase());
        }
        return s.length() == 0 ? "value" : s.toString();
    }

    /** A test class name from the area of the app the scenario is about: CartTest, LoginTest, SearchTest. */
    private static String className(String scenario, String method) {
        String s = " " + scenario.toLowerCase() + " ";
        String[][] areas = {
                {"checkout", "Checkout"}, {"payment", "Payment"}, {"cart", "Cart"}, {"basket", "Cart"},
                {"search", "Search"}, {"filter", "Filter"}, {"sort", "Sort"}, {"profile", "Profile"},
                {"setting", "Settings"}, {"sign up", "SignUp"}, {"signup", "SignUp"}, {"register", "SignUp"},
                {"logout", "Logout"}, {"log out", "Logout"}, {"login", "Login"}, {"log in", "Login"},
                {"sign in", "Login"}, {"product", "Product"}, {"order", "Order"}, {"menu", "Menu"}};
        for (String[] a : areas) {
            if (s.contains(" " + a[0])) return a[1] + "Test";
        }
        String base = method.length() > 30 ? method.substring(0, 30).replaceAll("[a-z]*$", "") : method;
        return capitalize(base.isEmpty() ? "Mobile" : base) + "Test";
    }

    private static String pad(String s, int width) {
        return s + " ".repeat(Math.max(0, width - s.length()));
    }

    /** Generic, public actions added to every generated test. */
    private static final String REUSABLE_ACTIONS = """

                private static By id(String shortId) {
                    return AppiumBy.id(APP_PACKAGE + ":id/" + shortId);
                }

                private static By text(String visibleText) {
                    return AppiumBy.androidUIAutomator("new UiSelector().text(\\"" + visibleText + "\\")");
                }

                private WebDriverWait waitFor() {
                    WebDriverWait wait = new WebDriverWait(driver, TIMEOUT);
                    wait.ignoring(StaleElementReferenceException.class);
                    return wait;
                }

                /** Returns the n-th element matching the locator (1 = first) once it is there. */
                public WebElement find(By by, int n) {
                    return waitFor().until(d -> {
                        List<WebElement> all = d.findElements(by);
                        return all.size() >= n ? all.get(n - 1) : null;
                    });
                }

                public WebElement find(By by) {
                    return find(by, 1);
                }

                public void tap(By by, int n) {
                    waitFor().until(d -> {
                        List<WebElement> all = d.findElements(by);
                        if (all.size() < n || !all.get(n - 1).isDisplayed()) return false;
                        all.get(n - 1).click();
                        return true;
                    });
                }

                public void tap(By by) {
                    tap(by, 1);
                }

                public void type(By by, int n, String value) {
                    WebElement field = find(by, n);
                    field.clear();
                    field.sendKeys(value);
                }

                public void type(By by, String value) {
                    type(by, 1, value);
                }

                public String textOf(By by, int n) {
                    return waitFor().until(d -> {
                        List<WebElement> all = d.findElements(by);
                        return all.size() >= n ? all.get(n - 1).getText().trim() : null;
                    });
                }

                public String textOf(By by) {
                    return textOf(by, 1);
                }

                /** "$ 49.99" -> 49.99 */
                public double amountOf(By by) {
                    return Double.parseDouble(textOf(by).replaceAll("[^0-9.]", ""));
                }

                public int countOf(By by) {
                    return driver.findElements(by).size();
                }

                public boolean isShown(By by) {
                    try {
                        new WebDriverWait(driver, Duration.ofSeconds(5)).until(ExpectedConditions.visibilityOfElementLocated(by));
                        return true;
                    } catch (TimeoutException e) {
                        return false;
                    }
                }

                public void verifyText(By by, int n, String expected) {
                    String[] actual = {""};
                    try {
                        waitFor().until(d -> {
                            List<WebElement> all = d.findElements(by);
                            if (all.size() < n) return false;
                            actual[0] = all.get(n - 1).getText().trim();
                            return actual[0].equals(expected);
                        });
                    } catch (TimeoutException e) {
                        // the assertion below reports what was shown instead
                    }
                    Assert.assertEquals(actual[0], expected, "Text of " + by);
                }

                public void verifyText(By by, String expected) {
                    verifyText(by, 1, expected);
                }

                public void verifyAmount(By by, double expected) {
                    Assert.assertEquals(amountOf(by), expected, 0.001, "Amount shown by " + by);
                }

                public void verifyShown(By by) {
                    Assert.assertTrue(isShown(by), by + " is not shown");
                }

                public void verifyNotShown(By by) {
                    Assert.assertFalse(isShown(by), by + " should not be shown");
                }

                public void scrollToText(String visibleText) {
                    driver.findElement(AppiumBy.androidUIAutomator(
                            "new UiScrollable(new UiSelector().scrollable(true)).scrollIntoView(new UiSelector().text(\\""
                                    + visibleText + "\\"))"));
                }

                public void pressBack() {
                    driver.navigate().back();
                }

                public void hideKeyboardIfShown() {
                    if (driver.isKeyboardShown()) driver.hideKeyboard();
                }
            """;

    /** Constant name for a recorded locator (declared once), plus ", n" when it is the n-th match. */
    private static String locatorRef(String locator, String element, Map<String, String> names,
                                     Map<String, String> decls, Map<String, String> data) {
        int occurrence = 1;
        String base = locator;
        int bar = base.lastIndexOf('|');
        if (bar > 0 && base.substring(bar + 1).matches("\\d+")) {
            occurrence = Integer.parseInt(base.substring(bar + 1));
            base = base.substring(0, bar);
        }
        String name = names.get(base);
        if (name == null) {
            name = uniqueName(upperSnake(String.join(" ", elementWords(base, element))), decls, data);
            names.put(base, name);
            decls.put(name, byCode(base));
        }
        return occurrence > 1 ? name + ", " + occurrence : name;
    }

    /** A data constant for this value: reuses one with the same name and value, else a new unique name. */
    private static String dataConstant(Map<String, String> data, Map<String, String> decls, String base, String literal) {
        for (Map.Entry<String, String> e : data.entrySet()) {
            if (e.getKey().replaceAll("_\\d+$", "").equals(base) && e.getValue().equals(literal)) return e.getKey();
        }
        String name = uniqueName(base, data, decls);
        data.put(name, literal);
        return name;
    }

    @SafeVarargs
    private static String uniqueName(String base, Map<String, String>... taken) {
        java.util.function.Predicate<String> used = n -> java.util.Arrays.stream(taken).anyMatch(m -> m.containsKey(n))
                || n.equals("TEST_PASSWORD") || n.equals("APP_PACKAGE") || n.equals("TIMEOUT");
        if (!used.test(base)) return base;
        int k = 2;
        while (used.test(base + "_" + k)) k++;
        return base + "_" + k;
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
     * the feature (Scenario Outline), generic step definitions, the locators, reusable actions, hooks that
     * open/close the app, a runner, the Maven dependencies and a how-to. Also writes PASTE-ME.txt with every file
     * in one place. Returns the PASTE-ME.txt path.
     */
    private static Path generateCucumber(List<String[]> rows, String scenario, String method, String generated)
            throws IOException {
        String pkg = conf("codePackage", "mobile");
        String pkgPath = pkg.replace('.', '/');
        String tag = conf("cucumberTag", "mobile").replaceFirst("^@", "");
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
                    String name = elementName(elements, loc, stepName(loc, element, true));
                    steps.append(when).append("I tap \"").append(name).append("\"\n");
                    firstWhen = false;
                }
                case "type" -> {
                    String name = elementName(elements, loc, stepName(loc, element, false));
                    if (hidden) {
                        needsPassword = true;
                        steps.append(when).append("I enter the test password in \"").append(name).append("\"\n");
                    } else {
                        String col = column(examples, camel(List.of(inputName(loc).split(" "))), value);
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
                    String col = column(examples, "scrollTarget", text);
                    steps.append(when).append("I scroll to \"<").append(col).append(">\"\n");
                    firstWhen = false;
                }
                case "check" -> {
                    String name = elementName(elements, loc, stepName(loc, element, false));
                    String failed = result.startsWith("FAIL")
                            ? "    # fails at the moment: " + result.replaceFirst("^FAIL:\\s*", "") : "";
                    if (value.isEmpty()) {
                        steps.append(then).append("I see \"").append(name).append("\" is shown").append(failed).append("\n");
                    } else {
                        String col = column(examples, expectedName(loc, value, false), value);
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
        String featureName = String.join("_", methodWords(scenario));
        String featurePath = "src/test/resources/features/" + pkgPath + "/" + featureName + ".feature";
        files.put(featurePath, featureText(scenario, tag, steps.toString(), examples));

        StringBuilder registry = new StringBuilder();
        for (Map.Entry<String, String> e : elements.entrySet()) {
            String[] parts = e.getValue().split("\\|(?=\\d+$)");
            registry.append("        add(\"").append(esc(e.getKey())).append("\", ").append(parts[0])
                    .append(parts[1].equals("1") ? "" : ", " + parts[1]).append(");\n");
        }
        files.put("src/test/java/" + pkgPath + "/Locators.java", CUKE_ELEMENTS
                .replace("@PKG@", pkg).replace("@APP_PACKAGE@", esc(appPackage)).replace("@ELEMENTS@", registry.toString()));
        files.put("src/test/java/" + pkgPath + "/MobileActions.java", CUKE_ACTIONS.replace("@PKG@", pkg));
        files.put("src/test/java/" + pkgPath + "/Hooks.java", CUKE_HOOKS.replace("@PKG@", pkg).replace("@TAG@", tag));
        files.put("src/test/java/" + pkgPath + "/MobileSteps.java", CUKE_STEPS.replace("@PKG@", pkg));
        files.put("src/test/java/" + pkgPath + "/MobileTestRunner.java", CUKE_RUNNER
                .replace("@PKG@", pkg).replace("@TAG@", tag)
                .replace("@FEATURES@", "src/test/resources/features/" + pkgPath));
        files.put("pom-dependencies.xml", CUKE_POM);
        files.put("HOW-TO-RUN.md", CUKE_HOWTO.replace("@PKG@", pkg).replace("@PKG_PATH@", pkgPath)
                .replace("@FEATURE@", featurePath).replace("@TAG@", tag));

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
        all.append("Files to add to your project (").append(generated).append(")\n")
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

    private static String featureText(String scenario, String tag, String steps, Map<String, String> examples) {
        StringBuilder f = new StringBuilder();
        f.append("@").append(tag).append("\n")
         .append("Feature: ").append(capitalize(scenario)).append("\n\n")
         .append("  Scenario Outline: [<tcId>] - ").append(capitalize(scenario)).append("\n")
         .append("    Given the app is open\n")
         .append(steps)
         .append("\n    Examples:\n");
        List<String> header = new ArrayList<>(List.of("tcId"));
        List<String> row = new ArrayList<>(List.of("TC-01"));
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

    /** The short id (or value) of a locator: id=com.app:id/nameET -> nameET. */
    private static String idName(String locator) {
        String value = locatorValue(locator);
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

            /** The elements the feature files refer to, by the name used in the steps. */
            public final class Locators {

                public static final String APP_PACKAGE = "@APP_PACKAGE@";

                /** A locator, plus which match to use when several elements match it (1 = first). */
                public record Target(By by, int index) {}

                private static final Map<String, Target> BY_NAME = new LinkedHashMap<>();

                static {
            @ELEMENTS@    }

                private Locators() {}

                public static Target get(String name) {
                    Target target = BY_NAME.get(name);
                    if (target == null) {
                        throw new IllegalArgumentException("No element called \\"" + name + "\\" in Locators. Known: "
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

                private static void add(String name, By by) {
                    add(name, by, 1);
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
             * Common actions and checks. Each one waits for the element and retries while the screen is still
             * changing. n is which match to use when several elements match (1 = first).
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

                /** "$ 49.99" -> 49.99 */
                public double amountOf(By by, int n) {
                    return Double.parseDouble(textOf(by, n).replaceAll("[^0-9.]", ""));
                }

                public int countOf(By by) {
                    return driver.findElements(by).size();
                }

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
                        // the assertion below reports what was shown instead
                    }
                    Assert.assertEquals(last[0], expected, "Text of " + by + (n > 1 ? " (match " + n + ")" : ""));
                }

                public void verifyAmount(By by, int n, double expected) {
                    Assert.assertEquals(amountOf(by, n), expected, 0.001, "Amount shown by " + by);
                }

                public void verifyShown(By by, int n) {
                    Assert.assertTrue(isShown(by, n), by + " is not shown");
                }

                public void verifyNotShown(By by, int n) {
                    Assert.assertFalse(isShown(by, n), by + " should not be shown");
                }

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
                    } catch (RuntimeException ignored) {
                        // keyboard already closed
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
             * Opens the app before each scenario and closes it afterwards. Settings come from -Dname=value
             * (or an environment variable with the same name):
             *   target      local (default) or perfecto
             *   appiumUrl   local Appium server, default http://127.0.0.1:4723
             *   app         local: path to the .apk / perfecto: the app in the repository, e.g. PRIVATE:app.apk
             *               (leave empty if the app is already installed)
             *   udid        local: a device id from "adb devices" (optional)
             *   cloudName   perfecto: the "mycompany" part of mycompany.perfectomobile.com
             *   model, deviceName, platformVersion   perfecto: which device to use (optional;
             *               none given = any available Android device)
             * The Perfecto token is read from the PERFECTO_TOKEN environment variable.
             */
            public class Hooks {

                private static final ThreadLocal<AndroidDriver> DRIVER = new ThreadLocal<>();

                public static AndroidDriver driver() {
                    AndroidDriver driver = DRIVER.get();
                    if (driver == null) throw new IllegalStateException("Driver not started - is the scenario tagged @@TAG@?");
                    return driver;
                }

                @Before("@@TAG@")
                public void openApp(Scenario scenario) throws Exception {
                    UiAutomator2Options options = new UiAutomator2Options()
                            .setAppPackage(Locators.APP_PACKAGE)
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
                        perfecto.put("appPackage", Locators.APP_PACKAGE);
                        perfecto.put("autoInstrument", true);
                        perfecto.put("scriptName", scenario.getName());
                        if (!setting("app", "").isEmpty()) perfecto.put("app", setting("app", ""));
                        for (String key : new String[] {"model", "deviceName", "platformVersion"}) {
                            if (!setting(key, "").isEmpty()) perfecto.put(key, setting(key, ""));
                        }
                        if (!perfecto.containsKey("model") && !perfecto.containsKey("deviceName")
                                && !perfecto.containsKey("platformVersion")) {
                            perfecto.put("platformVersion", ".*"); // any free Android device
                        }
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

                @After("@@TAG@")
                public void closeApp(Scenario scenario) {
                    AndroidDriver driver = DRIVER.get();
                    if (driver == null) return;
                    try {
                        if (scenario.isFailed()) {
                            scenario.attach(driver.getScreenshotAs(OutputType.BYTES), "image/png", "failure screenshot");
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

            /** Generic steps that work with any element listed in Locators. */
            public class MobileSteps {

                private MobileActions ui() {
                    return new MobileActions(Hooks.driver());
                }

                @Given("the app is open")
                public void theAppIsOpen() {
                    Hooks.driver();
                }

                @When("I tap {string}")
                public void iTap(String element) {
                    Locators.Target t = Locators.get(element);
                    ui().tap(t.by(), t.index());
                }

                @When("I enter {string} in {string}")
                public void iEnterIn(String value, String element) {
                    Locators.Target t = Locators.get(element);
                    ui().type(t.by(), t.index(), value);
                }

                @When("I enter the test password in {string}")
                public void iEnterTheTestPasswordIn(String element) {
                    String password = System.getenv("TEST_PASSWORD");
                    if (password == null || password.isEmpty()) {
                        throw new IllegalStateException("Set the TEST_PASSWORD environment variable to the test account's password.");
                    }
                    Locators.Target t = Locators.get(element);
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
                    Locators.Target t = Locators.get(element);
                    ui().verifyText(t.by(), t.index(), expectedText);
                }

                @Then("I see {string} is shown")
                public void iSeeIsShown(String element) {
                    Locators.Target t = Locators.get(element);
                    ui().verifyShown(t.by(), t.index());
                }

                @Then("I see {string} is not shown")
                public void iSeeIsNotShown(String element) {
                    Locators.Target t = Locators.get(element);
                    ui().verifyNotShown(t.by(), t.index());
                }

                @Then("I see the amount {double} in {string}")
                public void iSeeTheAmountIn(double expected, String element) {
                    Locators.Target t = Locators.get(element);
                    ui().verifyAmount(t.by(), t.index(), expected);
                }
            }
            """;

    private static final String CUKE_RUNNER = """
            package @PKG@;

            import io.cucumber.testng.AbstractTestNGCucumberTests;
            import io.cucumber.testng.CucumberOptions;

            @CucumberOptions(
                    features = "@FEATURES@",
                    glue = "@PKG@",
                    tags = "@@TAG@",
                    plugin = {"pretty", "html:target/cucumber-report.html"})
            public class MobileTestRunner extends AbstractTestNGCucumberTests {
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
            <!-- The same version as selenium-support: without this, Appium takes the newest Selenium 4 it finds. -->
            <dependency>
                <groupId>org.seleniumhq.selenium</groupId>
                <artifactId>selenium-api</artifactId>
                <version>4.54.0</version>
            </dependency>
            <dependency>
                <groupId>org.seleniumhq.selenium</groupId>
                <artifactId>selenium-support</artifactId>
                <version>4.54.0</version>
            </dependency>
            <dependency>
                <groupId>org.testng</groupId>
                <artifactId>testng</artifactId>
                <version>7.10.2</version>
                <scope>test</scope>
            </dependency>
            <!-- Cucumber 8 needs Jackson to write its HTML report (Cucumber 7 does not). -->
            <dependency>
                <groupId>com.fasterxml.jackson.core</groupId>
                <artifactId>jackson-databind</artifactId>
                <version>2.23.1</version>
                <scope>test</scope>
            </dependency>
            <dependency>
                <groupId>com.fasterxml.jackson.datatype</groupId>
                <artifactId>jackson-datatype-jdk8</artifactId>
                <version>2.23.1</version>
                <scope>test</scope>
            </dependency>

            <!-- If your project already uses Cucumber, keep ITS version for both cucumber artifacts,
                 and if it already has Jackson, skip the two Jackson entries. -->
            <!-- If your project's testng version is different, keep yours. -->
            """;

    private static final String CUKE_HOWTO = """
            # Run the scenario in your project

            ## 1. Copy the files
            | File | Put it in your project at |
            |---|---|
            | `@FEATURE@` | the same path |
            | `Locators.java`, `MobileActions.java`, `Hooks.java`, `MobileSteps.java`, `MobileTestRunner.java` | `src/test/java/@PKG_PATH@/` (package `@PKG@`) |
            | `pom-dependencies.xml` | add its dependencies to your `pom.xml` (skip ones you already have) |

            ## 2. Set the password (never in a file)
            ```powershell
            $env:TEST_PASSWORD = "<the test account's password>"
            ```
            (or set it once in "Edit environment variables for your account" and reopen the terminal / IDE)

            ## 3. Run
            Local emulator (start the emulator and `appium` first):
            ```powershell
            mvn test "-Dtest=MobileTestRunner" "-Dapp=C:/path/to/app.apk"
            ```
            Leave out `-Dapp` if the app is already installed. In IntelliJ you can also right-click
            `MobileTestRunner` > Run, or open the .feature file and click the green arrow next to the Scenario Outline.

            Perfecto (token in the PERFECTO_TOKEN environment variable):
            ```powershell
            mvn test "-Dtest=MobileTestRunner" "-Dtarget=perfecto" "-DcloudName=yourcloud" "-Dapp=PRIVATE:app.apk"
            ```

            If your pom runs a testng.xml, `-Dtest=MobileTestRunner` still runs just this runner.
            Report: `target/cucumber-report.html`. Only scenarios tagged `@@TAG@` run.

            ## 4. Reuse it
            - More data: add rows to the Examples table.
            - New scenarios: write new Scenario Outlines with the same steps (`I tap`, `I enter ... in`, `I see ... in`,
              `I see ... is shown`, `I see ... is not shown`, `I see the amount ... in`, `I scroll to`, `I press Back`).
            - New elements: add one line to `Locators.java`, e.g. `add("Checkout", id("checkoutBt"));`
            - Other checks in Java: use the methods in `MobileActions` (`textOf`, `amountOf`, `countOf`, `isShown`, ...).
            - Your project already opens the driver? Delete `Hooks.java` and make `Hooks.driver()` return your driver.
            - Your project already has steps with the same wording? Delete or rename the ones in `MobileSteps.java`.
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
    private static String between(String s, String start, String end) {
        int a = s.indexOf(start);
        if (a < 0) return "";
        int b = s.indexOf(end, a + start.length());
        return b < 0 ? "" : s.substring(a + start.length(), b);
    }

    /** The scenario as a few lower-case words for names: "Log in and add the item to the cart" -> login, and, ... */
    private static List<String> methodWords(String scenario) {
        String cleaned = (" " + scenario.toLowerCase() + " ").replaceAll("[^a-z0-9 ]", " ")
                .replaceAll(" log in ", " login ").replaceAll(" sign in ", " signin ").replaceAll(" (the|a|an) ", " ")
                .replaceAll(" (the|a|an) ", " ").trim();
        List<String> words = new ArrayList<>(cleaned.isEmpty() ? List.of() : List.of(cleaned.split("\\s+")));
        while (words.size() > 10) words.remove(words.size() - 1);
        List<String> filler = List.of("on", "in", "and", "to", "of", "with", "for", "at", "from", "into", "then");
        while (words.size() > 1 && filler.contains(words.get(words.size() - 1))) words.remove(words.size() - 1);
        if (words.isEmpty()) words.add("scenario");
        return words;
    }

    private static String methodName(String scenario) {
        String name = camel(methodWords(scenario));
        return Character.isDigit(name.charAt(0)) ? "test" + capitalize(name) : name;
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

    private static boolean ios() {
        return conf("platform", "android").trim().equalsIgnoreCase("ios");
    }

    /** parse <file.xml>: the element list of a saved screen (screens/NN.xml), without a device. */
    private static void parseFile(String[] args) throws Exception {
        if (args.length != 1) throw new LiveError("Usage: parse <screens/NN.xml>");
        String xml = Files.readString(Path.of(args[0]), StandardCharsets.UTF_8);
        boolean iosXml = xml.contains("XCUIElementType");
        List<Item> items = iosXml ? parseIosScreen(xml) : parseScreen(xml);
        System.out.println((iosXml ? "iOS" : "Android") + " screen " + args[0] + ": " + items.size() + " elements");
        for (int i = 0; i < items.size(); i++) {
            System.out.println("[" + (i + 1) + "] " + items.get(i).describe() + "   -> " + items.get(i).locator);
        }
    }

    private static final java.util.Set<String> IOS_CONTAINERS = java.util.Set.of("Application", "Window", "Other",
            "ScrollView", "Table", "CollectionView", "StatusBar", "NavigationBar", "TabBar", "Toolbar", "Keyboard",
            "WebView", "Group");
    private static final java.util.Set<String> IOS_TAPPABLE = java.util.Set.of("Button", "Cell", "Link", "Switch",
            "TextField", "SecureTextField", "SearchField", "TextView", "SegmentedControl", "Slider", "Stepper",
            "PickerWheel", "Tab", "MenuItem", "Icon");

    /** iOS page source (XCUITest): elements have type, name (accessibility identifier), label, value, visible. */
    private static List<Item> parseIosScreen(String xml) throws Exception {
        DocumentBuilderFactory factory = DocumentBuilderFactory.newInstance();
        factory.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
        Document doc = factory.newDocumentBuilder().parse(new InputSource(new StringReader(xml)));
        NodeList all = doc.getElementsByTagName("*");
        Map<String, Integer> nameTotals = new HashMap<>();
        Map<String, Integer> labelTotals = new HashMap<>();
        for (int i = 0; i < all.getLength(); i++) {
            Element e = (Element) all.item(i);
            if (!e.getAttribute("name").isEmpty()) nameTotals.merge(e.getAttribute("name"), 1, Integer::sum);
            if (!e.getAttribute("label").isEmpty()) labelTotals.merge(e.getAttribute("label"), 1, Integer::sum);
        }
        Map<String, Integer> nameSeen = new HashMap<>();
        Map<String, Integer> labelSeen = new HashMap<>();
        List<Item> items = new ArrayList<>();
        for (int i = 0; i < all.getLength(); i++) {
            Element e = (Element) all.item(i);
            String type = e.getAttribute("type").isEmpty() ? e.getTagName() : e.getAttribute("type");
            String cls = type.replace("XCUIElementType", "");
            String name = e.getAttribute("name");
            String label = e.getAttribute("label");
            String value = e.getAttribute("value");
            int nameIndex = name.isEmpty() ? 0 : nameSeen.merge(name, 1, Integer::sum);
            int labelIndex = label.isEmpty() ? 0 : labelSeen.merge(label, 1, Integer::sum);
            if (e.getAttribute("visible").equals("false")) continue;
            if (name.isEmpty() && label.isEmpty() && value.isEmpty()) continue;
            boolean tappable = IOS_TAPPABLE.contains(cls);
            if (IOS_CONTAINERS.contains(cls) && !tappable && !showAll) continue;
            Item it = new Item();
            it.cls = cls;
            it.id = name.equals(label) ? "" : name;          // XCUITest copies the label into name when no id is set
            it.text = label.isEmpty() ? (cls.equals("SecureTextField") ? "" : value) : label;
            it.desc = "";
            it.clickable = tappable;
            it.password = cls.equals("SecureTextField");
            it.checked = "1".equals(value) && cls.equals("Switch");
            if (!name.isEmpty() && nameTotals.get(name) == 1) {
                it.locator = "id=" + name;
            } else if (!label.isEmpty() && !it.password && labelTotals.get(label) == 1) {
                it.locator = "text=" + label;
            } else if (!name.isEmpty()) {
                it.locator = "id=" + name + "|" + nameIndex;
            } else if (!label.isEmpty() && !it.password) {
                it.locator = "text=" + label + "|" + labelIndex;
            } else {
                continue;
            }
            items.add(it);
        }
        return items;
    }

    private static List<Item> parseScreen(String xml) throws Exception {
        if (xml.contains("XCUIElementType")) return parseIosScreen(xml);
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
        if (ios()) {
            String quoted = javaString(value);
            return switch (kind) {
                case "id", "desc" -> findWith("accessibility id", value, occurrence);
                case "text" -> findWith("-ios predicate string", "label == " + quoted, occurrence);
                case "textcontains" -> findWith("-ios predicate string", "label CONTAINS " + quoted, occurrence);
                case "xpath" -> findWith("xpath", value, occurrence);
                default -> throw new LiveError("Unknown locator type '" + kind + "'. Use id, text, textcontains, desc or xpath.");
            };
        }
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
                                                                (PASTE-ME.txt, opened in Notepad)

                  java LiveDevice.java parse <screens/NN.xml>   list the elements of a saved screen (no device)

                Locators: id=..., text=..., textcontains=..., desc=..., xpath=...  (add |2 for the 2nd match)
                iOS (platform=ios): id = accessibility identifier, text = label (predicate), desc = accessibility id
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

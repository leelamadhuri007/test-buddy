package com.example.base;

import com.perfecto.reportium.client.ReportiumClient;
import com.perfecto.reportium.client.ReportiumClientFactory;
import com.perfecto.reportium.model.Job;
import com.perfecto.reportium.model.PerfectoExecutionContext;
import com.perfecto.reportium.model.Project;
import com.perfecto.reportium.test.TestContext;
import com.perfecto.reportium.test.result.TestResultFactory;
import io.appium.java_client.android.AndroidDriver;
import io.appium.java_client.android.options.UiAutomator2Options;
import org.openqa.selenium.OutputType;
import org.testng.ITestResult;
import org.testng.annotations.AfterMethod;
import org.testng.annotations.BeforeMethod;
import org.testng.annotations.Optional;
import org.testng.annotations.Parameters;

import java.io.File;
import java.lang.reflect.Method;
import java.net.URL;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.time.Duration;
import java.util.HashMap;
import java.util.Map;

/**
 * Opens an Android device before every test and closes it afterwards.
 *
 * target=local    : an emulator or phone on this PC, through a local Appium server (free, for practice).
 * target=perfecto : a real phone in the Perfecto cloud, with a Perfecto report per test.
 *
 * Set target in config.properties, or override per run: mvn test -Dtarget=perfecto
 */
public abstract class BaseTest {

    protected AndroidDriver driver;
    protected ReportiumClient reporting; // only used on Perfecto
    private String testName;

    @BeforeMethod(alwaysRun = true)
    @Parameters({"model"})
    public void setUp(@Optional("") String model, Method method) throws Exception {
        testName = method.getName();
        if ("perfecto".equalsIgnoreCase(Config.get("target"))) {
            startOnPerfecto(model);
        } else {
            startLocally();
        }
        System.out.println("=== " + testName + " ===");
    }

    private void startLocally() throws Exception {
        File apk = new File(Config.get("localApp"));
        if (!apk.isFile()) {
            throw new IllegalStateException("App not found at localApp=" + apk + " (see config.properties)");
        }
        UiAutomator2Options options = new UiAutomator2Options()
                .setApp(apk.getAbsolutePath())
                .setAppPackage(Config.get("appPackage"))
                .setAppWaitActivity("*")
                .setAutoGrantPermissions(true)
                .setNewCommandTimeout(Duration.ofSeconds(120))
                .setUiautomator2ServerLaunchTimeout(Duration.ofSeconds(120))
                .setAdbExecTimeout(Duration.ofSeconds(60));
        String device = Config.get("localDevice");
        if (!device.isBlank()) options.setUdid(device);

        driver = new AndroidDriver(new URL(Config.get("localAppiumUrl")), options);
    }

    private void startOnPerfecto(String model) throws Exception {
        Map<String, Object> perfecto = new HashMap<>();
        perfecto.put("securityToken", Config.securityToken());
        perfecto.put("app", Config.get("app"));
        perfecto.put("appPackage", Config.get("appPackage"));
        perfecto.put("autoInstrument", true);   // lets Perfecto capture more about the app
        perfecto.put("appiumVersion", "latest");
        perfecto.put("scriptName", testName);
        if (!model.isBlank()) perfecto.put("model", model);
        String osVersion = Config.get("platformVersion");
        if (!osVersion.isBlank()) perfecto.put("platformVersion", osVersion);

        UiAutomator2Options options = new UiAutomator2Options();
        options.setCapability("perfecto:options", perfecto);

        URL hub = new URL("https://" + Config.get("cloudName") + ".perfectomobile.com/nexperience/perfectomobile/wd/hub");
        driver = new AndroidDriver(hub, options); // pages use explicit waits, so no implicit wait here

        // Perfecto Reporting: names the test and groups runs into a job / project
        PerfectoExecutionContext context = new PerfectoExecutionContext.PerfectoExecutionContextBuilder()
                .withProject(new Project("My Demo App practice", "2.3.0"))
                .withJob(new Job(System.getProperty("jobName", "local-run"), 1))
                .withWebDriver(driver)
                .build();
        reporting = new ReportiumClientFactory().createPerfectoReportiumClient(context);
        reporting.testStart(testName, new TestContext("android"));
    }

    @AfterMethod(alwaysRun = true)
    public void tearDown(ITestResult result) {
        try {
            if (reporting != null) {
                if (result.isSuccess()) {
                    reporting.testStop(TestResultFactory.createSuccess());
                } else {
                    reporting.testStop(TestResultFactory.createFailure("Test failed", result.getThrowable()));
                }
                System.out.println("Perfecto report: " + reporting.getReportUrl());
            } else if (!result.isSuccess() && driver != null) {
                saveScreenshot();
            }
        } finally {
            if (driver != null) driver.quit(); // always release the device / end the session
        }
    }

    /** Local runs: keeps a screenshot of the screen at the moment a test failed. */
    private void saveScreenshot() {
        try {
            Path dir = Path.of("target", "screenshots");
            Files.createDirectories(dir);
            Path dest = dir.resolve(testName + ".png");
            Files.copy(driver.getScreenshotAs(OutputType.FILE).toPath(), dest, StandardCopyOption.REPLACE_EXISTING);
            System.out.println("Failure screenshot: " + dest.toAbsolutePath());
        } catch (Exception e) {
            System.out.println("Could not save a screenshot: " + e.getMessage());
        }
    }

    /** Marks a named step: in the Perfecto report on Perfecto, in the console locally. */
    protected void step(String description) {
        if (reporting != null) {
            reporting.stepStart(description);
        } else {
            System.out.println("  - " + description);
        }
    }
}

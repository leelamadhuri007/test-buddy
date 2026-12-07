package com.example.pages;

import io.appium.java_client.AppiumBy;
import io.appium.java_client.android.AndroidDriver;
import org.openqa.selenium.By;
import org.openqa.selenium.WebElement;
import org.openqa.selenium.support.ui.ExpectedConditions;
import org.openqa.selenium.support.ui.WebDriverWait;

import java.time.Duration;

/**
 * Shared helpers for every screen, plus the header bar (menu and cart) that sits on top of all of them.
 * Element IDs come from Sauce Labs My Demo App 2.3.0.
 */
public abstract class BasePage {

    protected static final String PKG = "com.saucelabs.mydemoapp.android";

    protected final AndroidDriver driver;
    private final WebDriverWait wait;

    // Header bar
    private final By menuButton = id("menuIV");
    private final By cartButton = id("cartRL");
    private final By cartBadge  = id("cartTV");

    protected BasePage(AndroidDriver driver) {
        this.driver = driver;
        this.wait = new WebDriverWait(driver, Duration.ofSeconds(20));
    }

    /** Full Android resource id, e.g. id("loginBtn") -> com.saucelabs.mydemoapp.android:id/loginBtn */
    protected static By id(String shortId) {
        return AppiumBy.id(PKG + ":id/" + shortId);
    }

    protected static By text(String visibleText) {
        return AppiumBy.androidUIAutomator("new UiSelector().text(\"" + visibleText + "\")");
    }

    protected WebElement waitFor(By locator) {
        return wait.until(ExpectedConditions.visibilityOfElementLocated(locator));
    }

    protected void tap(By locator) {
        wait.until(ExpectedConditions.elementToBeClickable(locator)).click();
    }

    protected void type(By locator, String value) {
        WebElement field = waitFor(locator);
        field.clear();
        field.sendKeys(value);
    }

    protected String textOf(By locator) {
        return waitFor(locator).getText();
    }

    protected boolean isShown(By locator) {
        try {
            new WebDriverWait(driver, Duration.ofSeconds(5))
                    .until(ExpectedConditions.visibilityOfElementLocated(locator));
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    /** Scrolls the screen until the element with this short id is visible (for buttons below the keyboard or fold). */
    protected void scrollTo(String shortId) {
        hideKeyboard();
        driver.findElement(AppiumBy.androidUIAutomator(
                "new UiScrollable(new UiSelector().scrollable(true))"
                        + ".scrollIntoView(new UiSelector().resourceId(\"" + PKG + ":id/" + shortId + "\"))"));
    }

    protected void hideKeyboard() {
        try {
            if (driver.isKeyboardShown()) driver.hideKeyboard();
        } catch (Exception ignored) {
            // no keyboard open
        }
    }

    // ---- header actions available on every screen ----

    public LoginPage openLoginFromMenu() {
        tap(menuButton);
        tap(text("Log In"));
        return new LoginPage(driver);
    }

    public CartPage openCart() {
        tap(cartButton);
        return new CartPage(driver);
    }

    /** Number shown on the cart icon, or 0 when the badge is hidden. */
    public int cartCount() {
        return isShown(cartBadge) ? Integer.parseInt(textOf(cartBadge).trim()) : 0;
    }
}

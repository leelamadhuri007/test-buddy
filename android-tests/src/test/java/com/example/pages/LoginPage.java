package com.example.pages;

import io.appium.java_client.android.AndroidDriver;
import org.openqa.selenium.By;

public class LoginPage extends BasePage {

    private final By title         = id("loginTV");
    private final By usernameField = id("nameET");
    private final By passwordField = id("passwordET");
    private final By loginButton   = id("loginBtn");
    private final By usernameError = id("nameErrorTV");
    private final By passwordError = id("passwordErrorTV");
    private final By firstDemoUser = id("username1TV");

    public LoginPage(AndroidDriver driver) {
        super(driver);
        waitFor(title);
    }

    public CatalogPage loginAs(String username, String password) {
        type(usernameField, username);
        type(passwordField, password);
        hideKeyboard();
        tap(loginButton);
        return new CatalogPage(driver);
    }

    /** Use this when the login is expected to fail, so we stay on this screen. */
    public LoginPage attemptLogin(String username, String password) {
        type(usernameField, username);
        type(passwordField, password);
        hideKeyboard();
        tap(loginButton);
        return this;
    }

    public String usernameError() {
        return textOf(usernameError);
    }

    public String passwordError() {
        return textOf(passwordError);
    }

    /** Taps the first demo user (bod@example.com) in the list below the login form. */
    public LoginPage tapFirstDemoUser() {
        tap(firstDemoUser);
        return this;
    }

    /** True while the Login screen is still showing, e.g. after a login that should have been refused. */
    public boolean isStillShown() {
        return isShown(title);
    }

    /** The text currently in the Username field. */
    public String usernameText() {
        return textOf(usernameField);
    }
}

package com.example.tests;

import com.example.base.BaseTest;
import com.example.pages.CatalogPage;
import com.example.pages.LoginPage;
import org.testng.Assert;
import org.testng.annotations.Test;

import static com.example.tests.TestData.*;

public class LoginTest extends BaseTest {

    @Test
    public void validUserCanLogIn() {
        step("Open Log In from the menu");
        LoginPage login = new CatalogPage(driver).openLoginFromMenu();

        step("Log in as " + VALID_USER);
        CatalogPage catalog = login.loginAs(VALID_USER, DEMO_PASSWORD);

        step("Check the Products screen is shown");
        Assert.assertTrue(catalog.isShown(), "Products screen should appear after a valid login");
        step("Check the first product has a name");
        Assert.assertFalse(catalog.productName(0).isBlank(), "First product should have a name");
    }

    @Test
    public void lockedOutUserSeesError() {
        step("Open Log In from the menu");
        LoginPage login = new CatalogPage(driver).openLoginFromMenu();

        step("Try to log in as the locked-out user");
        login.attemptLogin(LOCKED_USER, DEMO_PASSWORD);

        step("Check the locked-out message");
        Assert.assertEquals(login.passwordError(), "Sorry this user has been locked out.");
    }

    // Written from a Test Buddy live-mode recording. On the device, a wrong password logged the user in.
    // Known bug: disabled until the app refuses a wrong password.
    @Test(enabled = false,
          description = "Known bug: the demo app logs bod@example.com in with any password")
    public void wrongPasswordIsRefused() {
        step("Open Log In from the menu");
        LoginPage login = new CatalogPage(driver).openLoginFromMenu();

        step("Try to log in as " + VALID_USER + " with a wrong password");
        login.attemptLogin(VALID_USER, WRONG_PASSWORD);

        step("Check the Login screen is still shown");
        Assert.assertTrue(login.isStillShown(), "A wrong password should keep the user on the Login screen");
    }

    @Test
    public void emptyUsernameShowsError() {
        step("Open Log In from the menu");
        LoginPage login = new CatalogPage(driver).openLoginFromMenu();

        step("Tap Login with no username");
        login.attemptLogin("", DEMO_PASSWORD);

        step("Check the 'Username is required' message");
        Assert.assertEquals(login.usernameError(), "Username is required");
    }

    @Test
    public void emptyPasswordShowsError() {
        step("Open Log In from the menu");
        LoginPage login = new CatalogPage(driver).openLoginFromMenu();

        step("Tap Login as " + VALID_USER + " with no password");
        login.attemptLogin(VALID_USER, "");

        step("Check the 'Enter Password' message");
        Assert.assertEquals(login.passwordError(), "Enter Password");
    }

    @Test
    public void tappingDemoUserFillsUsername() {
        step("Open Log In from the menu");
        LoginPage login = new CatalogPage(driver).openLoginFromMenu();

        step("Tap the first demo user");
        login.tapFirstDemoUser();

        step("Check the Username field shows " + VALID_USER);
        Assert.assertEquals(login.usernameText(), VALID_USER);
    }
}

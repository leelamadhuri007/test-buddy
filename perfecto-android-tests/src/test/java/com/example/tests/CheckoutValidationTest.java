package com.example.tests;

import com.example.base.BaseTest;
import com.example.pages.CatalogPage;
import com.example.pages.CheckoutPage;
import org.testng.Assert;
import org.testng.annotations.Test;

import static com.example.tests.TestData.*;

public class CheckoutValidationTest extends BaseTest {

    @Test
    public void emptyShippingAddressShowsErrors() {
        step("Add the first product to the cart");
        new CatalogPage(driver).openProduct(0).addToCart();

        step("Go to checkout; log in when asked");
        new CatalogPage(driver).openCart()
                .proceedToCheckoutNotLoggedIn()
                .loginAs(VALID_USER, DEMO_PASSWORD);

        step("Tap To Payment with every address field empty");
        CheckoutPage checkout = new CheckoutPage(driver).submitEmptyShippingAddress();

        step("Check the Full Name error message");
        Assert.assertEquals(checkout.fullNameError(), "Please provide your full name.");

        step("Check the app did NOT move on to the payment screen");
        Assert.assertTrue(checkout.isOnShippingScreen(), "Should still be on the shipping address screen");
    }
}
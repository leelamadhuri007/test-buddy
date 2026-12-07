package com.example.tests;

import com.example.base.BaseTest;
import com.example.pages.CatalogPage;
import com.example.pages.CheckoutPage;
import org.testng.Assert;
import org.testng.annotations.Test;

import static com.example.tests.TestData.*;

public class CheckoutTest extends BaseTest {

    @Test
    public void fullCheckoutCompletesOrder() {
        step("Add the first product to the cart");
        CatalogPage catalog = new CatalogPage(driver);
        catalog.openProduct(0).addToCart();

        step("Go to checkout; log in when asked");
        new CatalogPage(driver).openCart()
                .proceedToCheckoutNotLoggedIn()
                .loginAs(VALID_USER, DEMO_PASSWORD);

        step("Enter the shipping address");
        CheckoutPage checkout = new CheckoutPage(driver)
                .enterShippingAddress(FULL_NAME, STREET, CITY, STATE, ZIP, COUNTRY);

        step("Enter test payment details");
        checkout.enterPayment(FULL_NAME, CARD, EXPIRY, CVV);

        step("Check the review screen shows a total");
        Assert.assertFalse(checkout.reviewTotal().isBlank(), "Review screen should show a total");

        step("Place the order");
        checkout.placeOrder();

        step("Check the order is complete");
        Assert.assertEquals(checkout.completeMessage(), "Checkout Complete");
    }
}

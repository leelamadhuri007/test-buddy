package com.example.pages;

import io.appium.java_client.android.AndroidDriver;
import org.openqa.selenium.By;

/**
 * The checkout flow: shipping address -> payment -> review -> complete.
 * The screens reuse some IDs (e.g. paymentBtn), so each step waits for its own screen first.
 */
public class CheckoutPage extends BasePage {

    // Shipping address screen
    private final By shippingHeading = id("enterShippingAddressTV");
    private final By fullName  = id("fullNameET");
    private final By address1  = id("address1ET");
    private final By city      = id("cityET");
    private final By state     = id("stateET");
    private final By zip       = id("zipET");
    private final By country   = id("countryET");
    private final By nextButton = id("paymentBtn"); // "To Payment" / "Review Order" / "Place Order"
    private final By fullNameError = id("fullNameErrorTV");

    // Payment screen
    private final By paymentHeading = id("enterPaymentMethodTV");
    private final By cardName   = id("nameET");
    private final By cardNumber = id("cardNumberET");
    private final By expiry     = id("expirationDateET");
    private final By cvv        = id("securityCodeET");

    // Review screen
    private final By reviewList  = id("placeOrderRV");
    private final By totalAmount = id("totalAmountTV");

    // Complete screen
    private final By completeTitle = id("completeTV");

    public CheckoutPage(AndroidDriver driver) {
        super(driver);
    }

    public CheckoutPage enterShippingAddress(String name, String street, String cityName,
                                             String stateName, String zipCode, String countryName) {
        waitFor(shippingHeading);
        type(fullName, name);
        type(address1, street);
        type(city, cityName);
        scrollTo("stateET");
        type(state, stateName);
        scrollTo("zipET");
        type(zip, zipCode);
        scrollTo("countryET");
        type(country, countryName);
        scrollTo("paymentBtn");
        tap(nextButton);
        return this;
    }

    /** Demo app only: it accepts any test card and never charges anything. */
    public CheckoutPage enterPayment(String nameOnCard, String number, String expiryMMYY, String securityCode) {
        waitFor(paymentHeading);
        type(cardName, nameOnCard);
        type(cardNumber, number);
        type(expiry, expiryMMYY);
        type(cvv, securityCode);
        scrollTo("paymentBtn");
        tap(nextButton);
        return this;
    }

    public String reviewTotal() {
        waitFor(reviewList);
        scrollTo("totalAmountTV");
        return textOf(totalAmount);
    }

    public CheckoutPage placeOrder() {
        scrollTo("paymentBtn");
        tap(nextButton);
        return this;
    }

    public String completeMessage() {
        return textOf(completeTitle);
    }

    /** Taps "To Payment" without filling in any of the address fields. */
    public CheckoutPage submitEmptyShippingAddress() {
        waitFor(shippingHeading);
        scrollTo("paymentBtn");
        tap(nextButton);
        return this;
    }

    /** The red message under the Full Name field. */
    public String fullNameError() {
        scrollTo("fullNameErrorTV");
        return textOf(fullNameError);
    }

    /** True while the app is still on the shipping address screen. */
    public boolean isOnShippingScreen() {
        return isShown(shippingHeading);
    }
}

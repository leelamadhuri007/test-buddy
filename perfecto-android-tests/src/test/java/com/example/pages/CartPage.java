package com.example.pages;

import io.appium.java_client.android.AndroidDriver;
import org.openqa.selenium.By;

public class CartPage extends BasePage {

    private final By title          = id("productTV");      // "My Cart"
    private final By emptyTitle     = id("noItemTitleTV");  // "No Items"
    private final By itemNames      = id("titleTV");
    private final By itemCount      = id("itemsTV");        // e.g. "2 items"
    private final By removeButton   = id("removeBt");
    private final By checkoutButton = id("cartBt");

    public CartPage(AndroidDriver driver) {
        super(driver);
    }

    public boolean isEmpty() {
        return isShown(emptyTitle);
    }

    public String firstItemName() {
        return textOf(itemNames);
    }

    public String itemCountText() {
        return textOf(itemCount);
    }

    public CartPage removeFirstItem() {
        tap(removeButton);
        return this;
    }

    /** Goes to checkout. If you're not logged in, the app shows the login screen first. */
    public CheckoutPage proceedToCheckout() {
        waitFor(title);
        tap(checkoutButton);
        return new CheckoutPage(driver);
    }

    public LoginPage proceedToCheckoutNotLoggedIn() {
        waitFor(title);
        tap(checkoutButton);
        return new LoginPage(driver);
    }
}

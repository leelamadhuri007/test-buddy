package com.example.pages;

import io.appium.java_client.android.AndroidDriver;
import org.openqa.selenium.By;

public class CartPage extends BasePage {

    private final By title          = id("productTV");      // "My Cart"
    private final By emptyTitle     = id("noItemTitleTV");  // "No Items"
    private final By itemNames      = id("titleTV");
    private final By itemPrices     = id("priceTV");
    private final By itemQuantities = id("noTV");
    private final By itemCount      = id("itemsTV");        // e.g. "2 items"
    private final By totalPrice     = id("totalPriceTV");   // e.g. "$ 59.98"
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

    public boolean isShown() {
        return hasText(title, "My Cart"); // waits: the product page uses the same id for the product name
    }

    /** Name of the cart item at this position (0 = first). */
    public String itemName(int index) {
        return textOf(itemNames, index);
    }

    /** Price of the cart item at this position, as a number. */
    public double itemPrice(int index) {
        return amount(textOf(itemPrices, index));
    }

    /** Quantity of the cart item at this position. */
    public int itemQuantity(int index) {
        return Integer.parseInt(textOf(itemQuantities, index).trim());
    }

    /** Number of items in the cart, from the total line ("1 Items" becomes 1). */
    public int totalItems() {
        return number(textOf(itemCount));
    }

    /** The cart total as a number. */
    public double totalPrice() {
        return amount(textOf(totalPrice));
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

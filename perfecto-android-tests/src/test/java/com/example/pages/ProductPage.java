package com.example.pages;

import io.appium.java_client.android.AndroidDriver;
import org.openqa.selenium.By;

public class ProductPage extends BasePage {

    private final By title       = id("productTV");
    private final By plus        = id("plusIV");
    private final By quantity    = id("noTV");
    private final By addToCart   = id("cartBt");

    public ProductPage(AndroidDriver driver) {
        super(driver);
        waitFor(title);
    }

    public String name() {
        return textOf(title);
    }

    public ProductPage increaseQuantity() {
        scrollTo("plusIV");
        tap(plus);
        return this;
    }

    public int quantity() {
        return Integer.parseInt(textOf(quantity).trim());
    }

    public ProductPage addToCart() {
        scrollTo("cartBt");
        tap(addToCart);
        return this;
    }

    /** Goes back to the Products list with the phone's Back button. */
    public CatalogPage backToCatalog() {
        hideKeyboard();
        driver.navigate().back();
        return new CatalogPage(driver);
    }
}

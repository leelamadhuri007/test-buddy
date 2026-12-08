package com.example.pages;

import io.appium.java_client.android.AndroidDriver;
import org.openqa.selenium.By;
import org.openqa.selenium.WebElement;

import java.util.ArrayList;
import java.util.List;

/** The "Products" screen the app opens on. */
public class CatalogPage extends BasePage {

    private final By title         = id("productTV");
    private final By productImages = id("productIV");
    private final By productNames  = id("titleTV");
    private final By productPrices  = id("priceTV");
    private final By sortButton     = id("sortIV");
    private final By priceAscOption = id("priceAscCL");
    private final By priceDescOption = id("priceDesCL");
    private final By nameDescOption = id("nameDesCL");

    public CatalogPage(AndroidDriver driver) {
        super(driver);
    }

    public boolean isShown() {
        return isShown(title) && "Products".equals(textOf(title));
    }

    /** Opens the product at this position in the list (0 = first). */
    public ProductPage openProduct(int index) {
        waitFor(productImages);
        List<WebElement> products = driver.findElements(productImages);
        products.get(index).click();
        return new ProductPage(driver);
    }

    public String productName(int index) {
        waitFor(productNames);
        return driver.findElements(productNames).get(index).getText();
    }

    /** Opens the sort menu and picks "Price - Ascending" (cheapest first). */
    public CatalogPage sortByPriceLowToHigh() {
        tap(sortButton);
        tap(priceAscOption);
        return this;
    }

    /** Opens the sort menu and picks "Price - Descending" (most expensive first). */
    public CatalogPage sortByPriceHighToLow() {
        tap(sortButton);
        tap(priceDescOption);
        return this;
    }

    /** Opens the sort menu and picks "Name - Descending" (Z to A). */
    public CatalogPage sortByNameZToA() {
        tap(sortButton);
        tap(nameDescOption);
        return this;
    }

    /** The price of the product at this position, as a number ("$ 7.99" becomes 7.99). */
    public double productPrice(int index) {
        waitFor(productPrices);
        String text = driver.findElements(productPrices).get(index).getText();
        return Double.parseDouble(text.replaceAll("[^0-9.]", ""));
    }

    /** Sorts by price (high to low) and opens the first product: the most expensive one. */
    public ProductPage openMostExpensiveProduct() {
        sortByPriceHighToLow();
        return openProduct(0);
    }

    /** The prices of all products currently visible on screen, top to bottom, as numbers. */
    public List<Double> visibleProductPrices() {
        waitFor(productPrices);
        List<Double> prices = new ArrayList<>();
        for (WebElement price : driver.findElements(productPrices)) {
            prices.add(Double.parseDouble(price.getText().replaceAll("[^0-9.]", "")));
        }
        return prices;
    }
}

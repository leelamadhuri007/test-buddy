package com.example.tests;

import com.example.base.BaseTest;
import com.example.pages.CatalogPage;
import org.testng.Assert;
import org.testng.annotations.Test;

import java.util.Collections;
import java.util.List;

public class SortTest extends BaseTest {

    @Test
    public void sortByPriceLowToHighPutsCheapestFirst() {
        CatalogPage catalog = new CatalogPage(driver);

        step("Sort products by price, low to high");
        catalog.sortByPriceLowToHigh();

        double first  = catalog.productPrice(0);
        double second = catalog.productPrice(1);

        step("Check the first price " + first + " is not more than the second " + second);
        Assert.assertTrue(first <= second, "List should be cheapest first, but got " + first + " then " + second);

        step("Check the cheapest product costs 7.99");
        Assert.assertEquals(first, 7.99, 0.001);
    }

    @Test
    public void sortByPriceHighToLowPutsMostExpensiveFirst() {
        CatalogPage catalog = new CatalogPage(driver);

        step("Sort products by price, high to low");
        catalog.sortByPriceHighToLow();

        step("Read the prices shown on screen");
        List<Double> prices = catalog.visibleProductPrices();
        Assert.assertTrue(prices.size() >= 2, "Expected at least 2 products on screen, but found " + prices.size());

        double first   = prices.get(0);
        double highest = Collections.max(prices);

        step("Check the first price " + first + " is the highest of the prices shown " + prices);
        Assert.assertEquals(first, highest, 0.001,
                "List should be most expensive first, but the first price is " + first + " and the prices are " + prices);

        step("Check the most expensive product costs " + TestData.HIGHEST_PRODUCT_PRICE);
        Assert.assertEquals(first, TestData.HIGHEST_PRODUCT_PRICE, 0.001,
                "First price after sorting high to low should be " + TestData.HIGHEST_PRODUCT_PRICE + ", but was " + first);
    }

    @Test
    public void sortByNameZToAPutsTShirtYellowFirst() {
        CatalogPage catalog = new CatalogPage(driver);

        step("Sort products by name, Z to A");
        catalog.sortByNameZToA();

        step("Check the first product is " + TestData.FIRST_PRODUCT_NAME_Z_TO_A);
        Assert.assertEquals(catalog.productName(0), TestData.FIRST_PRODUCT_NAME_Z_TO_A,
                "Wrong first product after sorting by name Z to A");
    }
}

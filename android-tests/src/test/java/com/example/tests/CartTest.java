package com.example.tests;

import com.example.base.BaseTest;
import com.example.pages.CartPage;
import com.example.pages.CatalogPage;
import com.example.pages.ProductPage;
import org.testng.Assert;
import org.testng.annotations.Test;

import java.util.Collections;

import static com.example.tests.TestData.DEMO_PASSWORD;
import static com.example.tests.TestData.VALID_USER;

public class CartTest extends BaseTest {

    // From a Test Buddy live-mode session. Names and prices are read from the app, not written in the test,
    // so it keeps working when the catalog changes.
    @Test
    public void loggedInUserCanAddMostExpensiveProductToCart() {
        step("Log in as " + VALID_USER);
        CatalogPage catalog = new CatalogPage(driver).openLoginFromMenu().loginAs(VALID_USER, DEMO_PASSWORD);
        Assert.assertTrue(catalog.isShown(), "Products screen should appear after logging in");

        step("Sort by price (high to low) and open the first product");
        catalog.sortByPriceHighToLow();
        double highestShown = Collections.max(catalog.visibleProductPrices());
        ProductPage product = catalog.openProduct(0);
        String productName = product.name();
        double productPrice = product.price();
        Assert.assertEquals(productPrice, highestShown, 0.001,
                "The first product after sorting should have the highest price");

        step("Add " + productName + " to the cart");
        product.addToCart();
        Assert.assertEquals(product.cartCount(), 1, "Cart badge should show 1");

        step("Open the cart and check it holds that product");
        CartPage cart = product.openCart();
        Assert.assertTrue(cart.isShown(), "My Cart screen should open");
        Assert.assertEquals(cart.itemName(0), productName, "Cart item name");
        Assert.assertEquals(cart.itemQuantity(0), 1, "Cart item quantity");
        Assert.assertEquals(cart.itemPrice(0), productPrice, 0.001, "Cart item price");
        Assert.assertEquals(cart.totalItems(), 1, "Number of items in the cart total");
        Assert.assertEquals(cart.totalPrice(), productPrice, 0.001, "Cart total");
    }

    @Test
    public void addProductUpdatesCart() {
        CatalogPage catalog = new CatalogPage(driver);

        step("Note the first product's name and open it");
        String expectedName = catalog.productName(0);
        ProductPage product = catalog.openProduct(0);

        step("Add it to the cart");
        product.addToCart();

        step("Check the cart badge shows 1");
        Assert.assertEquals(product.cartCount(), 1, "Cart badge should show 1");

        step("Open the cart and check the product is there");
        CartPage cart = product.openCart();
        Assert.assertEquals(cart.firstItemName(), expectedName);
    }

    @Test
    public void quantityTwoAddsTwoItems() {
        step("Open the first product and set quantity to 2");
        ProductPage product = new CatalogPage(driver).openProduct(0).increaseQuantity();
        Assert.assertEquals(product.quantity(), 2);

        step("Add to cart and check the badge shows 2");
        product.addToCart();
        Assert.assertEquals(product.cartCount(), 2);
    }

    @Test
    public void removingLastItemEmptiesCart() {
        step("Add the first product to the cart");
        ProductPage product = new CatalogPage(driver).openProduct(0).addToCart();

        step("Remove it from the cart");
        CartPage cart = product.openCart().removeFirstItem();

        step("Check the cart is empty");
        Assert.assertTrue(cart.isEmpty(), "Cart should show 'No Items'");
    }

    // Known bug: disabled until the app opens the product page for Sauce Labs Bike Light again.
    @Test(enabled = false,
          description = "Known bug: tapping Sauce Labs Bike Light opens a blank browser instead of the product page")
    public void highestAndTwoLowestPricedProductsShowThreeInCartBadge() {
        CatalogPage catalog = new CatalogPage(driver);

        step("Sort products by price, high to low, and add the most expensive one to the cart");
        catalog.sortByPriceHighToLow();
        String highestName = catalog.productName(0);
        ProductPage product = catalog.openProduct(0).addToCart();
        Assert.assertEquals(product.cartCount(), 1, "Cart badge should show 1 after adding " + highestName);

        step("Go back, sort by price low to high, and add the cheapest product");
        catalog = product.backToCatalog().sortByPriceLowToHigh();
        String cheapestName = catalog.productName(0);
        product = catalog.openProduct(0).addToCart();
        Assert.assertEquals(product.cartCount(), 2, "Cart badge should show 2 after adding " + cheapestName);

        step("Go back, sort by price low to high again, and add the second cheapest product");
        catalog = product.backToCatalog().sortByPriceLowToHigh();
        String secondCheapestName = catalog.productName(1);
        Assert.assertNotEquals(secondCheapestName, cheapestName,
                "The two lowest-priced products should be different products");
        product = catalog.openProduct(1).addToCart();

        step("Check the cart badge shows 3");
        Assert.assertEquals(product.cartCount(), 3,
                "Cart badge should show 3 after adding " + highestName + ", " + cheapestName
                        + " and " + secondCheapestName);
    }
}

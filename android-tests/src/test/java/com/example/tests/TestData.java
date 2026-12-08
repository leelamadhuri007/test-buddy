package com.example.tests;

/** Demo users built into Sauce Labs My Demo App. They only exist inside the app; no real account is involved. */
final class TestData {
    static final String VALID_USER    = "bod@example.com";
    static final String LOCKED_USER   = "alice@example.com";
    static final String DEMO_PASSWORD = "10203040";
    static final String WRONG_PASSWORD = "not-the-password"; // any value that is not DEMO_PASSWORD

    // Made-up shipping details and a standard test card number. The demo app never charges anything.
    static final String FULL_NAME = "Test User";
    static final String STREET    = "1 Test Street";
    static final String CITY      = "Testville";
    static final String STATE     = "TS";
    static final String ZIP       = "12345";
    static final String COUNTRY   = "Testland";
    static final String CARD      = "4111111111111111";
    static final String EXPIRY    = "0330";
    static final String CVV       = "123";

    // Catalog products
    static final String FIRST_PRODUCT_NAME_Z_TO_A = "Test.allTheThings() T-Shirt (yellow)";
    static final double HIGHEST_PRODUCT_PRICE     = 49.99;

    private TestData() {}
}

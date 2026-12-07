# Sauce Labs My Demo App 2.3.0: screens and element IDs

Read from the app's open-source layouts (github.com/saucelabs/my-demo-app-android, tag 2.3.0).
Every id below is a short id: in code use `id("loginBtn")` from `BasePage`, which expands to
`com.saucelabs.mydemoapp.android:id/loginBtn`. Only use ids listed here or already in `pages/`;
anything else must be found with Appium Inspector first.

Package: `com.saucelabs.mydemoapp.android`. The app opens on the Catalog ("Products") screen.

## Header (on every screen)
| What | id | Notes |
|---|---|---|
| Menu button | `menuIV` | content-desc "View menu" |
| Sort button | `sortIV` | catalog only |
| Cart button | `cartRL` | content-desc "Tap to view you cart" |
| Cart badge number | `cartTV` | hidden when cart is empty |
| Menu list | `menuRV` | items are `itemTV`; texts include "Catalog", "Log In", "Log Out" |

## Login
| What | id | Notes |
|---|---|---|
| Title | `loginTV` | "Login" |
| Username field | `nameET` | |
| Password field | `passwordET` | |
| Login button | `loginBtn` | |
| Username error | `nameErrorTV` | "Username is required" |
| Password error | `passwordErrorTV` | "Enter Password" or "Sorry this user has been locked out." |
| Demo user rows | `username1TV` (bod@example.com), `username2TV` (alice@example.com, locked out), `username3TV` (visual@example.com) | tapping fills the fields |
| Biometric button | `bioMetricIB` | |

Demo users: `bod@example.com` / `10203040` (valid), `alice@example.com` / `10203040` (locked out).

## Catalog ("Products")
| What | id | Notes |
|---|---|---|
| Title | `productTV` | "Products" |
| Product list | `productRV` | |
| Product image (tap to open) | `productIV` | one per product |
| Product name | `titleTV` | one per product |
| Product price | `priceTV` | one per product, shown as "$ 29.99" (space after $) |
| Rating | `rattingV` | |
| Sort options dialog | opened by `sortIV` | tap one of the rows below |
| Sort: Name - Ascending (A to Z) | `nameAscCL` | default order; first product "Sauce Labs Backpack" |
| Sort: Name - Descending (Z to A) | `nameDesCL` | first product "Test.allTheThings() T-Shirt (yellow)" |
| Sort: Price - Ascending (low to high) | `priceAscCL` | first product "Sauce Labs Onesie", $ 7.99 |
| Sort: Price - Descending (high to low) | `priceDesCL` | |

## Product details
| What | id | Notes |
|---|---|---|
| Product name | `productTV` | |
| Price | `priceTV` | |
| Colors list | `colorRV` | |
| Minus / quantity / plus | `minusIV` / `noTV` / `plusIV` | quantity starts at 1 |
| Add to cart | `cartBt` | "Add to cart" |
| Description | `descTV` | |

## Cart ("My Cart")
| What | id | Notes |
|---|---|---|
| Title | `productTV` | "My Cart" |
| Empty cart title | `noItemTitleTV` | "No Items" |
| Go Shopping (empty cart) | `shoppingBt` | |
| Items list | `productRV` | each item: `titleTV`, `priceTV`, `colorIV`, `minusIV`, `noTV`, `plusIV`, `removeBt` |
| Item count | `itemsTV` | e.g. "2 items" |
| Total price | `totalPriceTV` | e.g. "$59.98" |
| Proceed To Checkout | `cartBt` | shows Login first if not logged in |

## Checkout: shipping address
| What | id |
|---|---|
| Heading | `enterShippingAddressTV` |
| Full name / Address 1 / Address 2 | `fullNameET` / `address1ET` / `address2ET` |
| City / State / Zip / Country | `cityET` / `stateET` / `zipET` / `countryET` |
| Errors | `fullNameErrorTV`, `address1ErrorTV`, `cityErrorTV`, `zipErrorTV`, `countryErrorTV` |
| To Payment | `paymentBtn` |

## Checkout: payment
| What | id |
|---|---|
| Heading | `enterPaymentMethodTV` |
| Name on card / Card number / Expiry / Security code | `nameET` / `cardNumberET` / `expirationDateET` / `securityCodeET` |
| Errors | `nameErrorTV`, `cardNumberErrorTV`, `expirationDateErrorTV`, `securityCodeErrorTV` ("Value looks invalid.") |
| Billing same as shipping checkbox | `billingAddressCB` |
| Review Order | `paymentBtn` |

## Checkout: review
| What | id |
|---|---|
| Items list | `placeOrderRV` |
| Delivery name / address / city / country | `fullNameTV` / `addressTV` / `cityTV` / `countryTV` |
| Card holder / number / expiry | `cardHolderTV` / `cardNumberTV` / `expirationDateTV` |
| Item count / total | `itemNumberTV` / `totalAmountTV` |
| Place Order | `paymentBtn` |

## Checkout complete
| What | id | Notes |
|---|---|---|
| Title | `completeTV` | "Checkout Complete" |
| Thank you text | `thankYouTV` | |
| Continue Shopping | `shoopingBt` | (spelled this way in the app) |

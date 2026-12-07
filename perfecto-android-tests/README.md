# Perfecto Android practice tests (Java + Appium + TestNG)

Automated tests for **Sauce Labs My Demo App 2.3.0**, a free demo shop app made for practising
mobile automation. It has built-in demo users, so no real account is ever used.

## Project layout
```
pom.xml                         dependencies (Appium 11.1, TestNG, Perfecto Reporting)
testng.xml                      which tests run, and on which devices
src/test/resources/config.properties   cloud name, app, package
src/test/java/com/example/
  base/Config.java              reads the settings
  base/BaseTest.java            opens/closes a Perfecto device and the report for every test
  pages/BasePage.java           shared helpers (waits, scrolling) + header (menu, cart)
  pages/LoginPage.java          login screen
  pages/CatalogPage.java        "Products" list (the app's start screen)
  pages/ProductPage.java        product details, quantity, Add to cart
  pages/CartPage.java           My Cart, remove, Proceed To Checkout
  pages/CheckoutPage.java       shipping -> payment -> review -> Checkout Complete
  tests/TestData.java           demo users and made-up checkout details
  tests/LoginTest.java          valid login, locked-out user, empty username
  tests/CartTest.java           add to cart, quantity 2, remove item
  tests/CheckoutTest.java       full checkout flow
```

## Two ways to run
`target` in `src/test/resources/config.properties` picks where tests run:
- `target=local` (default): the Android emulator on this PC through a local Appium server. Free, unlimited.
- `target=perfecto`: real phones in the Perfecto cloud (needs a Perfecto account; steps 2-4 below).
  Or switch for one run: `mvn test -Dtarget=perfecto`

### Running locally (emulator)
Installed on this PC: Android SDK command-line tools, emulator and an Android 11 image in
`%LOCALAPPDATA%\Android\Sdk`, plus Appium 4 with the UiAutomator2 driver (via npm).

1. Close other heavy apps (the emulator needs about 2 GB of free RAM).
2. Start the emulator in its own terminal and wait until Android's home screen shows:
   ```powershell
   emulator -avd practice_phone
   ```
3. Start Appium in another terminal and leave it running:
   ```powershell
   appium
   ```
4. Run tests from this folder:
   ```powershell
   mvn test -Dtest=LoginTest
   ```
   Steps print in the console. If a test fails, a screenshot is saved in `target\screenshots\`.

## 1. Java and Maven
Already installed on this PC: Microsoft OpenJDK 17 (via winget) and Apache Maven 3.9.16
(from the official Apache download, in `%USERPROFILE%\tools\apache-maven-3.9.16`, added to your user PATH).

On another PC: `winget install Microsoft.OpenJDK.17`, then download Maven's "Binary zip" from
https://maven.apache.org/download.cgi, unzip it, and add its `bin` folder to PATH.

## 2. Upload the app to Perfecto
In Perfecto: **Manage > Repository > Upload**, and pick
the downloaded `mda-2.3.0-27.apk`. Keep the file name.

## 3. Set your cloud name
In `src/test/resources/config.properties`, change `cloudName=mycompany` to yours
(the part before `.perfectomobile.com`).

## 4. Set your Perfecto security token (never put it in the code)
In Perfecto: your profile > Security Token. Then, for the current terminal:
```powershell
$env:PERFECTO_TOKEN = "paste-token-here"
```

## 5. Run
```powershell
mvn test
```
Run just one class:
```powershell
mvn test -Dtest=LoginTest
```
Each test prints a `Perfecto report:` link with the video, screenshots and steps.

## Adding more tests
1. Use Appium Inspector (connected to Perfecto) to find element IDs on a new screen.
2. Make a page class in `pages/` that `extends BasePage`.
3. Make a test class in `tests/` that `extends BaseTest`, and add it to `testng.xml`.

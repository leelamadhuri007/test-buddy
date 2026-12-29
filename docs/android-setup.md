# Android setup guide (Windows)

This guide takes you from the [Quick start](../README.md#quick-start-windows) to your first passing Android test. It
is written for Windows and PowerShell. Finish the Quick start first: website and API tests need nothing from this page.

**Do Android tests already run on your computer? Change nothing.** You do not need to upgrade Appium, its driver, Java
or Node.js for this guide. The versions below are for a new installation.

## How the parts work together

```text
Test Buddy  -->  Appium  -->  UiAutomator2 driver  -->  ADB  -->  your phone or emulator
 (the test)     (server)     (taps and types)        (connection)
```

| Part | What it does |
|---|---|
| Android Studio and the Android SDK | Google's tools. They bring ADB and the emulator |
| ADB | Finds phones and emulators and talks to them |
| Java (a JDK) | Appium's Android driver uses it |
| Appium | The server that receives Test Buddy's steps |
| UiAutomator2 | Appium's Android driver: it does the tapping and typing. It is installed separately |

## Phone or emulator?

You need only one of them.

| | A real phone | An emulator (a pretend phone on your screen) |
|---|---|---|
| Good when | You have an Android phone and a USB cable that carries data | You have no phone to spare |
| Android version | 8 or newer | 8 or newer |
| Your computer | Android Studio alone: 8 GB of memory | Google asks for 16 GB of memory and 16 GB of free disk space |

Google does not support Android Studio on Windows computers with an ARM processor. Tests install the app and tap through
it like a person would, so prefer a phone without anything important on it.

## Part 1: Install the tools

Everyone does this part once.

### Step 1: Android Studio

1. Download it from [developer.android.com/studio](https://developer.android.com/studio) and install it.
2. Open it once and accept the standard setup. It downloads the Android SDK.
3. In the welcome window, choose **More Actions > SDK Manager**. Note the **Android SDK Location** at the top. It is
   usually `C:\Users\<your name>\AppData\Local\Android\Sdk`.
4. On the **SDK Tools** tab, check that **Android SDK Platform-Tools** is installed.

### Step 2: Java

In PowerShell:

```powershell
winget install --id Microsoft.OpenJDK.17 -e
```

If you already have a JDK, version 9 or newer, keep it. A JRE is not enough.

### Step 3: Tell Windows where the tools are

Appium finds the tools through two environment variables, `ANDROID_HOME` and `JAVA_HOME`. Open a **new** PowerShell
window and look at them:

```powershell
$env:ANDROID_HOME
$env:JAVA_HOME
```

A line with a folder means it is set: leave it. For each one that shows nothing, run its line:

```powershell
setx ANDROID_HOME "$env:LOCALAPPDATA\Android\Sdk"
setx JAVA_HOME (Get-ChildItem "$env:ProgramFiles\Microsoft" -Directory -Filter "jdk-17*" | Select-Object -Last 1).FullName
```

If your SDK location in step 1 was different, use that folder in the first line. The second line is for the Java of
step 2. For another JDK, give its folder.

Test Buddy also needs to find `adb`, so add its folder to your PATH:

1. In the Windows Start menu, search for **Edit environment variables for your account** and open it.
2. Under **User variables**, select **Path**, then **Edit**, then **New**.
3. Enter `%LOCALAPPDATA%\Android\Sdk\platform-tools` and choose **OK** in every window.

Do not change PATH with `setx`: it can cut off a long PATH.

**Now close every PowerShell window and open a new one.** Open windows do not see the new values. Check:

```powershell
adb version
java -version
```

You should see a version for each.

### Step 4: Appium and its Android driver

The current Appium (version 4) needs a newer Node.js than Test Buddy itself. Check yours:

```powershell
node -v
npm.cmd -v
```

You need Node.js **22.22.2 or newer in version 22, 24.15.0 or newer in version 24, or 26 or newer**, and npm 10 or newer.
If yours is older, install the LTS version from [nodejs.org](https://nodejs.org/) and open a new window. Then:

```powershell
npm.cmd install -g appium
appium.cmd driver install uiautomator2
appium.cmd driver doctor uiautomator2
```

You should see `0 required fixes needed` at the end. Fixes it calls optional can stay as they are.

**Why `.cmd`?** Windows does not let PowerShell run scripts by default. There, `appium` and `npm` alone can stop with
*running scripts is disabled on this system*. `appium.cmd` and `npm.cmd` are the same programs and work without changing
any Windows setting. In the Command Prompt, `appium` alone works too.

## Part 2: Connect a device

Do **2A or 2B**, not both.

### 2A: A real phone

1. On the phone, open **Settings > About phone** and tap **Build number** 7 times. On Samsung phones it is under
   **About phone > Software information**.
2. Open **Developer options** (in Settings, or Settings > System) and turn on **USB debugging**.
3. Unlock the phone and connect it with the USB cable.
4. The phone asks **Allow USB debugging?** Tick *Always allow from this computer* and tap **Allow**. Do this only on your
   own computer.
5. In PowerShell, run:

```powershell
adb devices
```

You should see your phone's id followed by `device`. If it shows something else, or nothing, see
[If something goes wrong](#if-something-goes-wrong).

When you no longer test with the phone, turn **USB debugging** off again.

### 2B: An emulator

1. In Android Studio's welcome window, choose **More Actions > Virtual Device Manager**.
2. Choose **+**, then **Create Virtual Device**.
3. Pick a phone, for example a Pixel, and continue.
4. Pick a system image with Android 8 or newer. Download it if asked. Then choose **Finish**.
5. Press the **play** button next to the new device and wait until you see Android's home screen. The first start can
   take a few minutes.
6. In PowerShell, run:

```powershell
adb devices
```

You should see `emulator-5554` (the number can differ) followed by `device`.

## Part 3: Start Appium

Open a **new** PowerShell window and run:

```powershell
appium.cmd --address 127.0.0.1
```

Keep this window open while you test. Press Ctrl+C in it to stop Appium.

`--address 127.0.0.1` lets only your own computer use Appium. Without it, Appium also accepts connections from other
computers on your network, and whoever reaches it can control your phone.

## Part 4: Check everything

In another PowerShell window, go to the repository folder (the folder with the main README) and run:

```powershell
.venv\Scripts\python -m testbuddy devices
.venv\Scripts\python -m testbuddy doctor
```

The first command should show your device as `ready`. In the second one, look for this line under **What you can test**:

```text
  Android apps: Ready (a device is connected, and Appium has its Android driver)
```

Lines marked `--` are optional. The web app shows the same under **Devices & settings > Is this computer ready?**

## Part 5: Run your first Android test

The example tests a free demo shop, Sauce Labs My Demo App.

1. Download `mda-2.3.0-27.apk` from
   [its releases page](https://github.com/saucelabs/my-demo-app-android/releases) into your Downloads folder.
2. In the repository folder, make the app folder and copy the file there:

   ```powershell
   New-Item -ItemType Directory -Force web\data\apps\shared
   Copy-Item "$env:USERPROFILE\Downloads\mda-2.3.0-27.apk" web\data\apps\shared
   ```

3. If Test Buddy is running, stop it with Ctrl+C. Set the demo passwords and start it from the **same** window:

   ```powershell
   $env:TB_WEB_PASSWORD = "buddy123"
   $env:TB_DEMO_PASSWORD = "10203040"
   $env:TB_PLAN_VARIABLES = "TB_WEB_PASSWORD,TB_DEMO_PASSWORD"
   .venv\Scripts\python -m testbuddy_web
   ```

   These are the public passwords of the two demo apps, not real ones.
4. Open **Devices & settings**, enter `mda-2.3.0-27.apk` as the **App file (.apk)** and click **Save settings**.
5. Click **Test plans**. Under **Examples**, find **Log in and add the backpack to the cart** and click
   **Add to my plans**. Then click **▶ Run**.

Watch the phone: the app opens and the steps tick off. The run should end with **Passed** and "All 14 steps passed." The
first run takes longer, because Appium installs its helper apps on the device.

**Next time** you only need to connect the phone or start the emulator, start Appium (Part 3), and start Test Buddy.

## If something goes wrong

| What you see | What to do |
|---|---|
| *running scripts is disabled on this system* | Use `appium.cmd` and `npm.cmd` instead of `appium` and `npm` |
| `adb`, `java`, `node` or `appium.cmd` *is not recognized* | Open a new PowerShell window. If it stays, repeat the step that installs it. For `adb`, check the PATH entry in step 3 |
| Appium or npm says your Node.js version is not supported | Install the LTS version from nodejs.org (step 4) |
| `adb devices` lists nothing (phone) | Try another USB cable and port: some cables only charge. Then install the phone maker's [USB driver for Windows](https://developer.android.com/studio/run/oem-usb). For Google phones it is **Google USB Driver** in the SDK Manager, on the **SDK Tools** tab |
| `adb devices` says `unauthorized` | Unlock the phone and tap **Allow** |
| `adb devices` says `offline` | Unplug the phone and plug it in again, or restart the emulator |
| The emulator does not start, or says it needs hardware acceleration | Search the Start menu for **Turn Windows features on or off**, tick **Windows Hypervisor Platform** and restart the computer. Virtualization (Intel VT-x or AMD SVM) must also be on in the BIOS |
| Several devices are connected | Choose one with **Use this device** in Devices & settings, or unplug the others |
| **Appium server** is *not reachable* | Start Appium (Part 3) and keep its window open |
| **Appium Android driver** is *missing* | `appium.cmd driver install uiautomator2`, then restart Appium |
| *Appium's Android driver is not installed* after a run | The same |
| *Appium cannot find the Android SDK*, or *Appium cannot find Java* after a run | Check step 3. Then start Appium from a **new** window |
| The phone refuses the app (`INSTALL_FAILED_USER_RESTRICTED`) | Turn on **Install via USB** in Developer options (Xiaomi, OPPO, vivo and others) |
| *may not be read by test plans* | Set the variables of Part 5, step 3 in the window that starts Test Buddy, then restart it |

For more detail, run `appium.cmd driver doctor uiautomator2` and look at Appium's own window.

## Appium on another computer, or Test Buddy in Docker

- **Appium on another computer:** set its address in **Devices & settings > Appium server**. Test Buddy cannot see that
  computer's tools, so **Android apps** says *Can't check from here* and never that its driver is missing. Appium then has
  to accept connections from your computer: do this only on a network you trust.
- **Test Buddy in Docker:** the container cannot see phones or emulators on your computer. See
  [the Docker guide](docker.md).

## How this guide was checked

The commands and messages were checked on Windows 11 with Windows PowerShell 5.1, Appium 4.0.2 and its UiAutomator2
driver 10.6.0 in December 2026. The whole guide has not yet been followed from start to finish on a new Windows computer.

Official pages: [Android Studio](https://developer.android.com/studio/install),
[a real device](https://developer.android.com/studio/run/device),
[the emulator](https://developer.android.com/studio/run/managing-avds),
[Appium's requirements](https://appium.io/docs/en/latest/quickstart/requirements/) and
[its Android driver](https://appium.io/docs/en/latest/quickstart/uiauto2-driver/).

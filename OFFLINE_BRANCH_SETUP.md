# MONTEZ online/offline branch runtime

## How it works

MONTEZ is designed to keep one primary Windows computer at each branch. The branch computer runs the MONTEZ application against its own SQLite database. The central service uses PostgreSQL. After the device is enrolled and provisioned once while online, the local app can open and record supported branch transactions without internet.

When internet is available, a background worker checks in about every 20 seconds. It uploads branch transactions in order and marks them delivered only after the cloud confirms their event IDs. Repeated uploads are deduplicated by the cloud. When the local outbox is empty, the device refreshes cloud-owned reference data such as products, suppliers, permissions, receipt settings and that branch's stock.

## Install MONTEZ on a phone or tablet

MONTEZ is a mobile-friendly installable web app (PWA). It can be added to the home screen on Android phones and iPhones:

- Android: Open https://montez-liquor.vercel.app in Chrome, tap INSTALL MONTEZ APP (or Chrome's menu), then choose Install app.
- iPhone/iPad: Open https://montez-liquor.vercel.app in Safari, tap Share, choose Add to Home Screen, then tap Add.
- Install it while online so the app shell and phone icons are cached on the device.

The phone app is the touch-friendly interface. For offline branch trading, the phone connects over the local Wi-Fi network to the branch Windows computer, which owns the local SQLite database and sync queue. The phone does not keep a separate independent copy of the branch database.

## Windows branch computer setup

Prerequisites:

- Windows 10 or 11.
- Python 3.10 or newer.
- The complete MONTEZ Windows runtime ZIP supplied by the release.
- A registered, active branch with its unique branch code.
- Internet access during installation and first-time branch enrolment.

Extract the ZIP into a normal folder, then double-click INSTALL_MONTEZ_OFFLINE.cmd. Keep the computer online while the installer creates a dedicated Python environment under:

    %LOCALAPPDATA%\MONTEZ_LIQUOR\venv\

The installer installs and checks the packages listed in requirements.txt and creates a desktop shortcut for the branch. It also requests Windows administrator permission to allow TCP port 5007 only from the local subnet on Private networks. This firewall rule allows phones/tablets on the same trusted Wi-Fi network to connect; it does not publish the local server to the public internet. Set the Windows Wi-Fi network profile to Private and only use a trusted network.

The first dependency installation requires internet access. Once it completes, the installed Python runtime and packages remain on the computer, so starting the local application does not require internet.

The installer creates the local data directory under:

    %LOCALAPPDATA%\MONTEZ_LIQUOR_DATA\<BRANCH_CODE>\

The branch operator signs in with their active MONTEZ online username and password and enters the registered branch code during first-time enrolment. The bootstrap process downloads the branch's permitted data and creates a device credential. Keep that credential private. Only one active offline device is currently allowed per branch.

The local application opens on the Windows computer at:

    http://127.0.0.1:5007

The launcher also prints a line beginning Phone (same Wi-Fi) with the computer's local network address, for example:

    http://192.168.1.20:5007

Keep the application window, branch computer and Wi-Fi router running. On the phone, join the same Wi-Fi network, open the installed MONTEZ app, and enter the complete Phone (same Wi-Fi) address on its offline screen. You may turn mobile data off, but keep Wi-Fi on. If the phone is on a different network or Wi-Fi is switched off, it cannot reach the branch computer.

Do not copy one branch's database over another branch's computer. Do not delete or replace an existing local kaka_liquor.db during an upgrade.

## Local records, backups and synchronization

The branch SQLite database stores local sales, sale lines, payments, customers, credit accounts and repayments, purchases, purchase lines, expenses, stock movements and branch stock. A transactional outbox records supported changes in the same local database transaction as the business record. A restart does not reset the device identity or pending upload queue.

The application creates verified SQLite backups at startup and every six hours, retaining the newest 60 automatic snapshots in the local backup folder. Also keep a backup on a separate device or secure cloud location; a backup on the same computer does not protect against theft, fire or disk failure.

After connectivity returns, pending events upload automatically. Cloud-confirmed events are acknowledged by ID. If a central record changed while the branch was disconnected, the server rejects the conflicting event for review rather than silently overwriting the central change. Cloud master data is refreshed only after the local outbox is empty, so incoming stock updates cannot overwrite unuploaded local stock movements. The refresh replaces permission and safe-setting snapshots while preserving local transactions and existing product/supplier records.

## What still requires internet

M-Pesa STK prompts and provider verification, real-time cloud reports, cross-branch reporting and first-time branch enrolment require internet access. Manual M-Pesa details entered locally remain unverified until checked against the provider. The local application must not display a transaction as cloud-synchronized until the server has acknowledged it.

## Important limitation

The downloaded phone app does not independently run a local database on the phone. Offline branch sales from a phone require the Windows branch computer to be running and the phone to be connected to that computer over the same Wi-Fi/LAN. A phone with both internet and Wi-Fi disconnected cannot reach the branch computer. A fully standalone phone-only offline database and sync engine would require a separate native Android/iOS implementation.

## Release and safety status

The source branch includes automated tests for local outbox capture, cloud authentication, branch isolation, replay protection and the simulated flow from a disconnected local sale through cloud acknowledgement and master-data refresh. The Windows installer and launcher are parsed by a Windows PowerShell CI job, which also produces the install ZIP.

Do not use an unprovisioned local database for live trading. Do not delete the old Render persistent disk or database during recovery. The hosted website is the central service; offline trading is stored on the local Windows branch application.

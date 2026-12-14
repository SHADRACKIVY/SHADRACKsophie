# MONTEZ branch-local runtime (Phase 1)

## Operating model

MONTEZ is being prepared for one operator and one primary computer at each branch. The local runtime starts the existing Python application on that computer and uses a separate SQLite database for that branch. It does not require Render, Vercel, Neon, or an internet connection for local POS and business-record operations after the application files and Python are installed.

This is a local operating runtime, not yet the finished online/offline synchronization feature.

## Install on a branch computer

Prerequisites:

- Windows 10 or 11.
- Python 3.10 or newer.
- A local copy of this MONTEZ application repository.

From the repository folder, open PowerShell and run the following commands:

    Set-ExecutionPolicy -Scope Process Bypass
    .\INSTALL_MONTEZ_OFFLINE.ps1

The installer creates a desktop shortcut. On the first launch, MONTEZ asks securely for a new Administrator password. Do not use the old default password.

Start MONTEZ from the desktop shortcut. The local application opens at:

    http://127.0.0.1:5007

Keep the PowerShell window open while using the application. Close it only after finishing work.

## Local database and automatic backup

The launcher deliberately removes DATABASE_URL from the local process and sets both MONTEZ_DATA_DIR and KAKA_DATA_DIR to a branch-specific directory:

    %LOCALAPPDATA%\MONTEZ_LIQUOR_DATA\<BRANCH_CODE>\

The SQLite database is kaka_liquor.db. Automatic SQLite backups are stored in the backups subfolder. The current app's backup worker takes a snapshot at startup and every six hours, verifies SQLite integrity, and retains the newest 60 automatic snapshots.

The branch code entered during installation must be the exact unique code assigned to that branch. Each branch computer must use a different branch code. Keep the application repository folder in place because the desktop shortcut starts the application from that folder.

## Local change journal (sync groundwork)

When the local launcher starts, MONTEZ creates a stable device identity for that branch computer and installs SQLite triggers for branch operational records. Sales, sale lines, payments, customers, credit accounts and repayments, purchases, purchase lines, expenses, stock movements, and branch stock changes are added to a durable, ordered outbox in the same SQLite transaction as the original write. A restart does not reset the device identity or the queue. The outbox can be acknowledged only by explicit event IDs.

This is **not yet cloud synchronization**. The queue is currently local only: it is not uploaded, no event is marked delivered to Vercel/Neon, and no central report receives these records. The cloud receiver, secure per-device credentials, bootstrap/master-data download, ID reconciliation, replay, duplicate protection, and conflict handling still need to be completed and tested. Do not clear the outbox or treat a local transaction as centrally synchronized.

## What this phase does and does not do

This phase enables a branch computer to run the existing MONTEZ server locally using its durable SQLite database. Its existing application pages and transactions are handled by the local Python process; it is not merely a cached error page.

The current Vercel-hosted Progressive Web App has a service worker, but its offline page explicitly states that offline sales, purchases, expenses, stock changes, and synchronization are not enabled. A normal service-worker cache cannot make the Python server-side business logic work when the cloud server is unreachable.

**Automatic synchronization is not implemented by this phase.** A local SQLite database and the online Neon PostgreSQL database are separate data stores. Do not assume local sales will appear in the cloud until the device identity, branch-scoped outbox, authenticated synchronization API, idempotent replay, conflict handling, and two-way master-data refresh have been implemented and tested.

The next phase must synchronize at least: sales and sale lines/payments, branch stock and stock movements, purchases, expenses, customers and credit accounts/payments, and audit events. It must prevent duplicate transactions and reconcile stock/credit balances. Changes to central product definitions, permissions, and branch settings need an explicit cloud-to-device refresh policy.

## Connectivity-sensitive operations

Cash sales, local stock updates, purchases, expenses, and customer/credit records can be recorded in the local SQLite database while the computer is disconnected.

M-Pesa STK prompts, callback verification, cloud reports, and central cross-branch reporting require internet connectivity. When disconnected, M-Pesa codes can be recorded locally only where the existing workflow supports manual entry; they must remain unverified until reconciled with the provider.

## Safety

- Do not delete the local database or its backup folder.
- Do not copy one branch's database over another branch's database.
- Do not use the Vercel-hosted app as an offline POS until the synchronization phase has passed its tests.
- A backup on the same computer protects against application/database corruption, but not theft, fire, disk failure, or loss of the whole computer. External and cloud copies are required for those risks.

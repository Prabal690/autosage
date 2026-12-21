# AutoSage v1.0.0

Initial public release of the offline-first, read-only automotive diagnostic assistant. Includes a replay demo, local dashboard, deterministic safety rules, and optional local AI and voice support.

## Download and install

**Windows**

1. Install [Python 3.11](https://www.python.org/downloads/) and enable Add Python to PATH during its installation.
2. Download `AutoSage-v1.0.0-Windows.zip` below and extract it to a writable folder.
3. Double-click `Setup-AutoSage.cmd` to install dependencies and start AutoSage. After setup, double-click `AutoSage.exe` for subsequent launches.

**Linux and macOS**

1. Install Python 3.11, including its `venv` support.
2. Download `AutoSage-v1.0.0-Linux-macOS.tar.gz` below and extract it.
3. In the extracted folder, run `bash install.sh && bash start.sh`.

Open http://127.0.0.1:8000 to view the dashboard. Initial dependency installation requires internet access. The replay demo runs offline afterward and requires no vehicle hardware or AI model weights. Optional model and voice setup commands are documented in the README.

## Verification and safety

The release workflow runs the test suite on Windows and Ubuntu before publishing. Verify downloaded archives using `SHA256SUMS.txt`. AutoSage is a read-only monitoring and diagnostic-assistance system under Apache-2.0. See the included third-party notices and known limitations.

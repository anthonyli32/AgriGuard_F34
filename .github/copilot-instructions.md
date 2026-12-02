After every change to files under `AgriGuard_setup_kit`, run `sync_to_jetson.ps1` immediately after validation. Use its hash-based changed-file archive so only updated files are transferred. Confirm the transfer output before reporting completion. If a transfer cannot authenticate or fails, explicitly report it and do not claim the Jetson copy is current.

Firmware `.ino` or `.h` changes require Jetson file sync plus a separate explicit instruction to upload/re-upload them to the Mega; SCP does not flash the Arduino.

When the VS Code watch task is already running, verify that its process remains active instead of launching a second watcher.

Never save SSH passwords or other credentials in scripts, tasks, configuration, or source control. Use SSH key authentication for unattended sync.

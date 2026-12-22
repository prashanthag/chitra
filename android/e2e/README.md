# Android end-to-end test

Runs the debug APK on the `photos_test` emulator against a throwaway server
and checks folder-selective backup, de-duplication, the Uploads views and
latency thresholds. See the docstring in `e2e.py` for the step list.

```bash
cd android
./gradlew testDebugUnitTest                   # JVM unit tests
./gradlew assembleDebug -Pe2eHooks=true       # the E2E build (launch-extra hooks on)
../server/.venv/bin/python e2e/e2e.py           # ~3-5 min; artifacts land in e2e/out/
```

The app accepts launch extras only in the **E2E build** (`-Pe2eHooks=true`; see
`data/DebugHooks.kt`), so the script can set the server URL, enable backup,
choose folders and trigger a run without driving the UI. An ordinary debug
build ignores them: the launcher activity is exported, and in the APKs handed
to phones any other installed app could otherwise use them to redirect the
backup and the session.

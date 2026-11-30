# Queryroom Desktop for Windows

Extract the entire archive and open **Queryroom.exe** inside the **Queryroom** folder. Keep the executable and its accompanying files together. It opens Queryroom in a desktop window and starts a local API on `127.0.0.1:8765` while the window is open.

## Runtime requirements

| Requirement | Details |
| --- | --- |
| Windows | Windows 10 or 11 x64 with the Microsoft Edge WebView2 Runtime and .NET Framework newer than 4.6.2 |
| Workspace storage | The app starts with an embedded SQLite file. A reachable PostgreSQL workspace store is optional and enables approval-gated writes. |
| Redis | Optional. Provide a reachable Redis URL to use the repeat-question cache, schema cache, and API rate limits. |
| Target databases | Register PostgreSQL, MySQL, or MongoDB separately as in the web app. Use an address the Windows machine can reach. |
| Language model | Optional for manual queries and saved mappings. General natural-language generation needs a configured cloud or local model. |

The bundle includes the Python runtime, backend packages, and built React frontend. [Install WebView2 Evergreen Runtime](https://developer.microsoft.com/en-us/microsoft-edge/webview2/#download-section) if Windows does not already have it.

## First launch

1. Open **Queryroom.exe**. It creates the local settings and the SQLite workspace in `%LOCALAPPDATA%\Queryroom`, then opens the workspace as the local administrator.
2. To query an external database, open **Administration → Database connection → New connection**. Add and test a read connection whenever you’re ready. The local workspace stores your connections, query history, and saved mappings across restarts.

## Use PostgreSQL for workspace storage

1. Create a dedicated PostgreSQL database and a login that owns it. Start the Windows PostgreSQL service if the server is local.
2. In Queryroom’s desktop menu, choose **Settings → Edit desktop settings**. Set `DATABASE_URL` in that file. URL-encode special characters in the username or password and enter the actual PostgreSQL port.

   ~~~dotenv
   DATABASE_URL=postgresql+psycopg://queryroom:ENCODED_PASSWORD@127.0.0.1:5432/queryroom
   ~~~

3. Keep the generated `CREDENTIAL_KEYS`. Save the settings and reopen Queryroom. For a new PostgreSQL workspace, sign in with `BOOTSTRAP_USERNAME` and `BOOTSTRAP_PASSWORD` from the settings file.

SQLite and PostgreSQL are separate workspace stores. Edit `DATABASE_URL` back to an empty value to reopen the local workspace. If the configured PostgreSQL server is unreachable, Queryroom opens the separate local workspace and displays a notice. It retries the configured PostgreSQL workspace the next time you open the app.

To edit the desktop settings later, open the same file or launch `Queryroom.exe --configure`. A startup error leaves a short diagnostic in `%LOCALAPPDATA%\Queryroom\startup-error.txt`.

`Queryroom.exe --check-desktop` checks that the frontend renders in WebView2 and exits with a status code. In PowerShell, use `Start-Process .\Queryroom.exe --check-desktop -Wait -PassThru` and inspect `ExitCode`.

## Move an existing Queryroom workspace

Back up and restore the existing **platform PostgreSQL database** to a PostgreSQL endpoint reachable from Windows. Copy the original `CREDENTIAL_KEYS` into the desktop settings so existing connection URLs, provider keys, and query details can be decrypted. Sign in with your existing workspace account. Update saved URLs that use Docker-only service names or `host.docker.internal`. For a target database running directly on your Windows machine, use `127.0.0.1` and its actual port.

## Build the bundle

From the source checkout on Windows x64, run `.\scripts\build-desktop.ps1` in PowerShell with uv and Node.js 22 available. The script packages the locked Python dependencies and frontend build, then creates `dist\Queryroom-Windows-x64.zip` and prints its download and extracted sizes.

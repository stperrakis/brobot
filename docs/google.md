# Connect Google

BroBot needs your own free Google app, so that only you have the keys to your emails. Do this once,
in your computer's browser. Google sometimes renames these pages.

1. Open <https://console.cloud.google.com/projectcreate> and create a project, for example
   `brobot`. Make sure it is selected at the top of the page.
2. Enable both APIs:
   - <https://console.cloud.google.com/apis/library/gmail.googleapis.com>
   - <https://console.cloud.google.com/apis/library/calendar-json.googleapis.com>
3. Open <https://console.cloud.google.com/auth/overview> and choose **Get started**. Enter an app
   name and your email address, and choose the audience **External**.
4. Under **Audience**, find **Test users**, choose **Add users** and enter your own Gmail address.
   In "Testing" mode Google disconnects the app after 7 days. Repeat step 7 when that happens;
   emails from the gap are picked up afterwards. To avoid this, choose **Publish app**, which needs
   a homepage and a privacy policy address on the **Branding** page.
5. Under **Clients**, choose **Create client**, type **Desktop app**, then **Download JSON**.
6. Open the dashboard as `http://localhost:8000`, from another computer through the ssh tunnel (see
   the README). Google does not send you back to any other address.
7. In the settings, under **Google account**, choose the file and press **Connect Google**.
   Google warns that the app is not verified, because it is your own. Choose **Advanced**, then
   **Go to brobot**, and tick every permission box. You come back to the dashboard.

The file and the connection are stored in `secrets/` on the machine where BroBot runs, readable only by
your user. You can
then delete the file from your computer. Nothing is saved if the sign-in fails, and a different
Google account than before is refused.

Without the dashboard: copy the file to `secrets/credentials.json`, run `chmod 600` on it, and then
`.venv/bin/python -m scripts.google_auth` (with `--reports` or `--live` for more permissions).

**Read only** is the right choice for dry-run mode: Google itself blocks any change.

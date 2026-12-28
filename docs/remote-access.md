# Remote access

The dashboard listens only on the machine itself. The simplest way in is an SSH tunnel. Keep this
running on your computer and open <http://localhost:8000>:

```bash
ssh -N -L 8000:127.0.0.1:8000 USER@ADDRESS-OF-THE-PI
```

This also works away from home if you can reach SSH there, for example through a VPN.

**Never forward the dashboard's port on your router.** Ollama's port 11434 must stay local too.

## Through a tunnel connector on the same machine

Some remote access tools, such as Twingate or Cloudflare Tunnel, run a connector on the machine and
reach the dashboard from there.

If the connector can open `127.0.0.1:8000`, leave `BIND_HOST` as it is and only add the name you
type in the browser to `ALLOWED_HOSTS` in `.env`. With an `https://` address, also set
`COOKIE_SECURE=true`.

If it needs the network address of the machine (here `192.0.2.10`, use your own):

1. In `.env`, set `BIND_HOST=192.0.2.10` and `ALLOWED_HOSTS=192.0.2.10`.
2. Block direct access from your network. SSH is not affected. This needs `nftables`, and the rule is
   for port 8000:

   ```bash
   sudo cp systemd/brobot-firewall.service /etc/systemd/system/
   sudo install -D -m 644 systemd/firewall.conf /etc/systemd/system/brobot.service.d/firewall.conf
   sudo systemctl daemon-reload
   sudo systemctl enable --now brobot-firewall
   sudo systemctl restart brobot
   ```

   The second file stops the dashboard from starting if the block is not active.

3. Check both ways: the address must open through the tool, and must not open from your network
   without it.

Google sign-in works only through `localhost`, so use the SSH tunnel for connecting the account.

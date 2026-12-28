# WeAreBoss

A free WHM plugin that secures a cPanel server from one page. It installs the programs that are missing, turns on the security settings that matter, and shows what is still open.

Created by [Rahul Verma](https://github.com/veerahulverma).

![The Security page on a new server](docs/security.png)

## Quick start

Run this as root on your server:

```
git clone https://github.com/veerahulverma/weareboss.git
cd weareboss
bash install.sh
```

Then open **WHM > Plugins > WeAreBoss**:

1. Press **Install all** under *Required programs*.
2. Press **Auto setup** next to it. It lists what it will do and asks first.
3. Set **Open ports** at the bottom of the page, and confirm the change within 5 minutes.

Installing the plugin changes nothing by itself. Every setting waits for your click.

## Requirements

- cPanel/WHM with root access
- AlmaLinux, Rocky Linux, CloudLinux or RHEL, version 8 or 9

You do not need Cloudflare. The parts for it simply stay unused.

## Pages

| Page | What you do there |
|---|---|
| **Security** | Install programs, turn on security settings, choose the open ports |
| **Allow Port** | Choose which domains can open WHM and cPanel |
| **HTTPS Redirect** | Send visitors from port 80 to https |
| **Cloudflare** | Keep the Cloudflare address list current and watch your tunnels |
| **About** | See the version and update the plugin |

## Security

The page reads the real state from the server each time, so settings you made earlier by hand count too.

### Required programs

| Program | Needed for |
|---|---|
| firewalld | Allow Port and Open ports |
| ImunifyAV | The daily malware scan and the malware email |
| mod_remoteip (Apache) | Seeing the real visitor behind Cloudflare |
| cloudflared | Opening WHM through a Cloudflare Tunnel (only if you want that) |

Install them one by one, or all with **Install all**.

- **firewalld:** every port in use is opened before the firewall starts, so nothing closes. If CSF or another firewall already runs, firewalld is not installed.
- **ImunifyAV:** its installer runs only when it carries a valid signature from CloudLinux.
- **cloudflared:** connect it afterwards with the command from your Cloudflare dashboard. The plugin never asks for the token.

### Auto setup, or your own choice

- **Auto setup** turns on every setting that is still off. A program that a setting needs is installed first.
- **Your own choice:** tick settings in the list and press **Set up selected**, or use the button next to a single setting.

The list is sorted into categories:

| Category | Setting | What it does |
|---|---|---|
| Malware | Daily scan | Updates ImunifyAV and checks every account at the time you choose |
| | Email when malware is found | Sends you the list of files. It never changes or deletes them |
| Sign-in | No password reset by email | Removes the reset link from the cPanel sign-in page |
| | Root password does not open cPanel | A leaked root password no longer opens every account |
| | Strong passwords only | New passwords need a strength of 65 or more |
| Updates | cPanel and system updates | Installs new versions every night |
| | Kernel updates | Includes the kernel. The server is never restarted for you |
| Firewall | Real visitor addresses | Logs and blocks use the visitor's address, not Cloudflare's |
| Database | Database for this server only | MySQL or MariaDB no longer answers other servers |
| Mail | Hourly email limit | Stops a hacked site from sending spam in bulk |
| | Encrypted sign-in for mail apps | Passwords are no longer sent as plain text |
| | Refuse mail to unknown addresses | Mail to names that do not exist is refused, not collected |
| PHP and Apache | Hidden login cookies | Page scripts cannot read PHP login cookies |
| | No passwords in PHP errors | Error reports leave out the values a command was called with |
| | Hidden version numbers | Attackers cannot read the exact version of Apache and PHP |
| | Accounts kept apart | Apache does not follow shortcut files into another account |

**Before you turn these on:**

- *Database for this server only* restarts the database once. It is refused while a database user may sign in from another server, or while one is connected.
- *Encrypted sign-in for mail apps* stops mail apps that are set up without SSL, until SSL is turned on in the app.
- *Refuse mail to unknown addresses* ends catch-all delivery to the main mailbox of an account. Forwards to a real address stay.

**Turn off** brings back the value from before. If a setting was already on when the plugin first saw it, the usual cPanel value is used.

### Open ports

Write down the ports that everyone may reach. All others are closed to the outside.

- The page shows which running programs lose their outside access, before you change anything.
- SSH can never be closed here.
- A new list is on trial for 5 minutes. Without your confirmation the earlier ports come back, also after a restart.
- A list that closes the WHM port you are using is refused.
- Ports 80 and 443 can be limited to Cloudflare. Use this only if all your sites are behind Cloudflare.

## Allow Port

For each main domain, and separately for WHM (port 2087) and cPanel (port 2083), choose one:

| Choice | Main domain | Subdomains |
|---|---|---|
| Allow | Opens | Opens |
| Host only | Opens | Blocked |
| Block | Blocked | Blocked |

The server's own hostname always stays open, so you cannot lock yourself out of WHM. Websites are not affected.

**How it works:** the plugin reads the domain name at the start of each encrypted connection and rejects blocked names in the firewall. A blocked request never starts a cPanel process. Once anything is blocked, connections that name no domain of this server are refused too.

**Behind Cloudflare**, some domains connect without a name. Those are closed even when set to Allow. Use the server's own hostname for them, or set their SSL mode to Full in Cloudflare and test again.

## HTTPS Redirect

Port 80 stays open but only redirects to https. You can leave out single domains, together with their subdomains.

Each newly added domain is tested through its public address when you save. If Cloudflare still reaches it on port 80 (SSL mode Flexible), a redirect would loop, so the domain is left off. Certificate checks keep working.

## Cloudflare

- **Address list:** once a day the official Cloudflare list is read, and the firewall and Apache are updated. A list that looks wrong is not used.
- **Tunnels:** every 10 minutes each `cloudflared` service, and each `cloudflared` in a saved PM2 list, is checked. One that is down is started. If it does not come back, the WHM contact address gets an email, at most once an hour.

Both are off after a new install.

## Updates

Open **About**. When a newer version is here, an **Update** button appears with the list of changes. Nothing is installed until you press it. Your choices are kept, and you can go back to the earlier version from the same page.

The daily scan and the malware email need version 1.2.0 or newer. They stop if you go back further than that.

## Privacy

The plugin sends no data about your server to its author. It connects only to GitHub (updates), Cloudflare (address list, cloudflared), CloudLinux (ImunifyAV) and the package sources of your server. To test the redirect, it also opens your own domains.

## Files on your server

| Path | Content |
|---|---|
| `/usr/local/cpanel/whostmgr/docroot/cgi/weareboss/` | The plugin |
| `/var/cpanel/weareboss/` | Your choices and the values from before |
| `/etc/cron.d/weareboss`, `/etc/cron.d/weareboss-scan` | Scheduled jobs, only while they are on |
| `/var/log/weareboss.log`, `/var/log/weareboss-scan.log` | What was changed, and the daily scan |

## Remove

```
bash uninstall.sh
```

This opens WHM and cPanel for every domain again and stops the redirect, the scheduled jobs and the malware email. Other settings of the Security page and the installed programs stay. Turn off what you do not want before you remove the plugin.

## For developers

Edit the files in `plugin/`, raise the number in `plugin/VERSION`, and push to `main`. Without a higher number no update is offered. Updates run as root on every server that installs them, so keep the GitHub account protected with two-step login.

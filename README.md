# WeAreBoss

A WHM plugin that sets up the security of a cPanel server from one page, controls which domains can open WHM (port 2087) and cPanel (port 2083), sends port 80 to https, and looks after Cloudflare.

Created by [Rahul Verma](https://github.com/veerahulverma).

## What it does

### Security

The page reads the state of every setting from the server, so settings made before the plugin count too. **Set up everything** does all that is missing. To choose yourself, tick what you want and press **Set up selected**. What is not installed yet gets an **Install** button.

| Category | Settings |
|---|---|
| Malware | ImunifyAV scanner, daily update and scan, email when something is found |
| Sign-in | No password reset by email, root password does not open cPanel accounts, strong passwords only |
| Updates | cPanel and system updates, kernel updates (the server is never restarted) |
| Firewall | Real visitor addresses behind Cloudflare, the Cloudflare Tunnel program, open ports |
| Database | MySQL or MariaDB answers on this server only, client file loading off (one short restart) |
| Mail | Hourly limit for each domain, encrypted sign-in for mail apps, mail to unknown addresses refused |
| PHP and Apache | Hidden login cookies, no values in PHP errors, hidden version numbers, accounts kept apart |

**Turn off** brings back the value that was there before. If the setting was already on when the plugin first saw it, the cPanel default is used.

**Open ports** closes everything that is not in your list. SSH always stays open. A new list is tried for 5 minutes: if you do not confirm it, the earlier ports come back, also after a restart. Ports 80 and 443 can be limited to Cloudflare. A list that would close the WHM port you are using is refused.

The database is not closed to other servers while a database user may sign in from one, or while one is connected.

### Allow Port

For each main domain, and for each port, choose one:

| Choice | Main domain | Subdomains |
|---|---|---|
| Allow | Opens | Opens |
| Host only | Opens | Blocked |
| Block | Blocked | Blocked |

The server's own hostname always stays open, so you cannot lock yourself out of WHM. Websites are not affected.

### HTTPS Redirect

Port 80 stays open but only redirects to https. You can leave out single domains, together with their subdomains. When you save, each newly added domain is tested through its public address. If Cloudflare still reaches it on port 80 (SSL mode Flexible), it is left off, because a redirect would loop. A second test after saving takes out any domain that loops anyway.

### Cloudflare

- **Address list:** once a day the official Cloudflare list is read. The firewalld sets `cloudflare4` and `cloudflare6` and the `RemoteIPTrustedProxy` lines in Apache are updated. The Security page creates them when you limit ports 80 and 443 to Cloudflare.
- **Tunnels:** every 10 minutes, each `cloudflared` system service and each `cloudflared` in a saved PM2 list is checked. One that is down is started. If it does not come back, the WHM contact address gets an email, at most once an hour.

The redirect, the address list update and the tunnel watch are off after a new install.

## Requirements

- cPanel/WHM with firewalld running
- Root access

## Install

```
git clone https://github.com/veerahulverma/weareboss.git
cd weareboss
bash install.sh
```

Then open **WHM > Plugins > WeAreBoss**.

## Updates

Open the **About** page. When this repository has newer plugin files, an **Update** button appears with the list of changes. Nothing is installed until you press it. You can go back to the earlier version from the same page. Your choices are kept, and the new version applies them again.

To release a change, edit the files in `plugin/`, **raise the number** in `plugin/VERSION`, and push to `main`. Without a higher number, no update is offered. Only the newest commit on `main` can be installed.

**Keep this GitHub account protected with two-step login.** Updates run as root on every server that installs them.

## How it works

The plugin reads the domain name at the start of each encrypted connection and rejects blocked names through firewalld. The kernel holds each new connection until that name is checked, so a blocked request never starts a cPanel process. Once anything is blocked, connections that name no domain of this server are refused too. Behind Cloudflare, some domains connect without a name. Those are closed even when set to Allow or Host only, so use the server's own hostname for them, or set their SSL mode to Full in Cloudflare and test again.

## Remove

```
bash uninstall.sh
```

Settings of the Security page stay on the server. Turn off what you do not want first. The daily scan and the malware email stop, because they use files of the plugin. They also stop if you go back to a version before 1.2.0.

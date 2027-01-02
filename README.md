# Ditana Configuration

The "brain" of the [Ditana GNU/Linux](https://ditana.org) installer — a structured knowledge base that drives the entire installation process.

## What is this?

This repository encodes everything the [Ditana installer](https://github.com/acrion/ditana-installer) needs to know about how a Ditana system is built, on top of vanilla Arch Linux:

- **Hardware properties** — auto-detected at installer start (GPU vendor, CPU vendor, virtualization, vulnerabilities, RAM, …)
- **Installation steps** — the sequence of dialogs and procedures the user walks through
- **Settings** — every package selection, every desktop tweak, every kernel flag, every system-hardening option
- **Configuration files** — default dotfiles, system configs, scripts, and templates deployed during installation
- **Scripts** — what runs during chroot, after first reboot, and at first or subsequent logins

All of this is expressed in [KDL v2](https://kdl.dev), a human-friendly document language. The installer code itself stays small; the real complexity lives here as data with logical relationships between settings.

The installer reads this repository at runtime — both at ISO build time and at installation time — so improvements ship to users without re-spinning an ISO.

## How the installer uses this repo

At a high level, the installer goes through these phases. Knowing this is essential before you can reason about *where* a snippet of code from this repo runs.

```
1. Hardware detection         ── settings with `detect=...` are evaluated
2. Settings load              ── all other settings get their default values
3. Dialog flow                ── installation-steps drive the user through dialogs
4. (real install only) Disk partitioning, mounting, pacstrap into /mnt
5. files/ → /mnt              ── files referenced by enabled settings are copied
6. arch-chroot /mnt:
     a. early-chroot-script   ── runs BEFORE user creation (patch /etc/skel here)
     b. user creation         ── /etc/skel becomes the new user's home
     c. chroot-script         ── system-level config in chroot
7. Reboot
8. ditana-initialize-system.service runs ONCE:
     a. root-script           ── post-install actions as root
9. User logs in, session-setup runs:
     a. first-login-{scripts,commands}  ── once per user, then deletes a marker
     b. login-{scripts,commands}        ── on every login
10. XDG autostart entries fire (per-DE handling)
```

Each setting can contribute snippets to any of these phases. The order of execution **within** a single phase is undefined — never write code that assumes "setting A's chroot-script runs before setting B's."

## Repository structure

```
ditana-config/
├── ditana-schema.json         # JSON schema; the contract for every KDL field
├── installation-steps.kdl     # Dialog sequence and UI structure
├── settings/
│   ├── hardware-detection.kdl # Auto-detected hardware properties
│   ├── base-packages.kdl      # Core packages always or conditionally installed
│   ├── installer-state.kdl    # User-entered state: disk, locale, user, …
│   └── dialogs/               # Settings corresponding to installer dialogs
│       ├── ai-tools.kdl
│       ├── browser.kdl
│       ├── desktop-appearance.kdl
│       ├── desktop-applications.kdl
│       ├── multimedia.kdl
│       ├── office.kdl
│       ├── user-profile.kdl
│       ├── desktop-environment/  # Compositor-specific settings
│       │   ├── cosmic.kdl
│       │   ├── niri.kdl
│       │   ├── wayfire.kdl
│       │   ├── xfce.kdl
│       │   └── wayland*.kdl       # Settings shared across Wayland DEs
│       ├── advanced/              # "Advanced Settings" submenu
│       │   ├── filesystem.kdl
│       │   ├── hardware-support.kdl
│       │   ├── kernel-selection.kdl
│       │   ├── network-security.kdl
│       │   ├── terminal-emulator.kdl
│       │   ├── terminal-tools.kdl
│       │   └── …
│       └── expert/                # "Expert Settings" submenu
│           ├── cpu-mitigations.kdl
│           ├── kernel-configuration.kdl
│           ├── system-allocator.kdl
│           ├── system-hardening.kdl
│           └── umask.kdl
├── folders/                   # Configuration files deployed during installation
│   ├── etc/
│   └── usr/
├── json-kdl-converter/        # Rust tool: converts KDL → JSON for the installer
├── tests/                     # Tests of helpers in folders/, run by validate-logic.py, not shipped
├── validate-logic.py          # Pre-commit logic + shellcheck validator
└── .pre-commit-config.yaml    # Hooks: kdlfmt, schema, logic, shellcheck
```

## KDL essentials

We use [KDL v2](https://kdl.dev). The features you'll meet in this repo:

| Feature | Syntax | Notes |
| --- | --- | --- |
| Comments | `// line`, `/* block */` | |
| Node comment | `/-` | Comments out the *next* node — useful to disable a setting temporarily |
| Strings | `"..."` | Standard double-quoted |
| Raw strings | `#"..."#` | Embed bash, sed, awk without escaping `"` and `\` |
| Higher raw levels | `##"..."##`, `###"..."###` | Use when content contains `"#` itself |
| Booleans | `#true`, `#false` | The `#` sigil is mandatory in KDL v2 |
| Null | `#null` | |
| Line continuation | `\` at end of line | Newline becomes whitespace |
| Children | `{ ... }` | Nested nodes |
| Properties | `name=value` | On the same node |

### Why every node starts with `-`

Every setting and every installation step starts with a literal hyphen as its node name:

```kdl
- name="install-audio" default-value=#true { ... }
```

The dash is just a node name. Our `json-kdl-converter` translates `- ...` nodes into JSON array elements; properties become object fields; children become nested arrays/objects. This convention keeps the KDL diff-friendly and lets us preserve insertion order.

### Strings vs raw strings — when to use which

Use a regular string `"..."` when the content has no embedded double quotes or backslashes that confuse you. Use a raw string `#"..."#` for any non-trivial bash, sed, or regex:

```kdl
chroot-script #"sed -i 's|@@KEYBOARD_DELAY@@|'"$KEYBOARD_DELAY"'|' /etc/foo"#
```

Without raw strings you'd be drowning in escapes. If the content itself contains `"#`, bump the level: `##"..."##`.

## Anatomy of a setting

```kdl
- name="install-audio" \
  dialog-name="Hardware Support Options" \
  short-description="Install Audio support" \
  long-description="Install PipeWire with PulseAudio and ALSA layers, …" \
  spdx-identifiers="MIT LGPL-2.1-or-later" \
  license-category="FOSS" \
  available="`some-precondition`" \
  default-value=#true {
    arch-packages "pipewire" "pipewire-alsa" "pipewire-pulse" "wireplumber"
    files "/etc/foo.conf"
    chroot-script "`usermod -aG audio {Settings.instance.get('user-name')}`"
}
```

The full field list is in `ditana-schema.json`. The most common ones:

| Field | Meaning |
| --- | --- |
| `name` | Unique identifier. Required. Used to reference this setting from other settings. Use `kebab-case`. |
| `dialog-name` | If present, the setting appears in the named dialog (must match a `name` in `installation-steps.kdl`). If absent, the setting is internal — invisible to the user. |
| `short-description` | One-line summary shown in the dialog. |
| `long-description` | Multi-paragraph help shown when the user presses `<Help>`. Triple-quoted strings (`"""…"""`) preserve newlines. The placeholders `$packages` and `$user-name` are substituted (see *Templated descriptions*). |
| `spdx-identifiers` | Space-separated SPDX license IDs. `""` for internal settings. |
| `license-category` | `FOSS` (default) or `CLOSED`, `CLOSED/FOSS` for mixed. |
| `default-value` | Initial value. Literal (`#true`, `#false`, `"..."`, integer) or a backtick logical expression. See *Logical expressions*. |
| `available` | Backtick logical expression. If it evaluates to false the dialog row is hidden. Defaults to true. |
| `detect` | Raku expression evaluated once at startup. Used in `hardware-detection.kdl`. Mutually exclusive with `default-value`. |
| `required-by-chroot` | If true, the setting's value is exported as a bash environment variable into the chroot installation script. The variable name is the setting name uppercased with `-` → `_`. |
| `arch-packages`, `aur-packages`, `flatpak-packages` | Packages to install if the setting is enabled. |
| `files` | Files from `folders/` to copy into the target system if the setting is enabled. |
| `early-chroot-script`, `chroot-script`, `root-script` | Script lines for the various lifecycle phases (see *Scripts*). |
| `first-login-scripts`, `login-scripts` | Paths to executable files (in `folders/`) sourced at first/every login. |
| `first-login-commands`, `login-commands` | Inline shell commands, executed at first/every login. |
| `autostart` | XDG autostart entries — `[only-show-in, script-path]` pairs. |
| `mime-defaults` | MIME associations — `[desktop-file, mime1, mime2, …]` arrays. |

### Templated descriptions

The installer substitutes a few magic tokens in `long-description`:

- `$packages` — expands to the comma-separated list of native + AUR + Flatpak packages this setting installs.
- `$user-name` — expands to the user's chosen login name.

This lets you write `"Installs $packages"` instead of duplicating the package list.

## Logical expressions in `default-value` and `available`

In `default-value` and `available`, a string wrapped in backticks is a **logical expression** over other settings:

```kdl
default-value="`install-cosmic AND virtual-environment`"
available="`NOT (install-hardened-stable-kernel OR install-hardened-lts-kernel)`"
default-value="`total-ram-gib >= 24`"
```

The expression language:

- **Operators**: `AND`, `OR`, `NOT`, parentheses
- **Comparisons**: `==`, `!=`, `<`, `<=`, `>`, `>=` (on numeric or string values)
- **References**: any `name=` of another setting in this repo
- **Result**: `True`, `False`, or `Unknown` (tristate logic)

### Tristate logic

When the expression refers to a setting whose value is undefined or undetermined (e.g. a hardware probe that found nothing conclusive), the outcome is `Unknown`. The operators handle this gracefully:

| `A` | `B` | `A AND B` | `A OR B` | `NOT A` |
| --- | --- | --- | --- | --- |
| True | Unknown | Unknown | True | False |
| False | Unknown | False | Unknown | True |
| Unknown | Unknown | Unknown | Unknown | Unknown |

In effect: a setting whose `default-value` evaluates to `Unknown` keeps its current value (often nothing); a dialog row with `available` evaluating to `Unknown` is hidden.

### Pitfalls

- **Boolean and numeric literals must NOT be backticked.** Write `default-value=#true`, not `` default-value="`true`" ``. Same for integers: `default-value=42`. The validator catches this with a clear error message.
- **Setting names must exist.** If you reference a typo'd name like `install-cosmik`, you'll get an exception at install time. Cross-check spellings.
- **No string interpolation here.** Backticks in `default-value` and `available` are *only* for the logical expression language above. The Raku interpolation rules described next do **not** apply.

## Backticks: Raku snippets

A backtick-wrapped string is a Raku snippet. Where the snippet appears determines what *kind of value* it should produce:

| Where | Produces | Example |
| --- | --- | --- |
| `default-value`, `available` | A boolean (or `Unknown`) — the snippet is a logical expression over other settings | `` `install-cosmic AND virtual-environment` `` |
| `chroot-script`, `early-chroot-script`, `root-script`, `first-login-commands`, `login-commands` | A shell line — the snippet is a Raku qq-string with `{...}` interpolations | `` `USER_NAME={Settings.instance.get('user-name')}` `` |

In the first case, the installer first substitutes every setting name with its current value, then evaluates the resulting boolean expression. In the second, the snippet goes through Raku's qq-string interpolation directly. Both forms accept arbitrary Raku — only the expected type of the result differs.

Setting names are referenced differently in the two contexts: as bare names in logical expressions (the substitution layer translates them to Raku-valid values before evaluation), and via `Settings.instance.get('name')` inside qq-string interpolations. Look at neighbouring entries in the same field if you're unsure.

## Hardware detection

Settings in `settings/hardware-detection.kdl` use `detect=` instead of `default-value=`. The string is a Raku expression evaluated **once** at installer startup:

```kdl
- name="intel-cpu" \
  detect="'/proc/cpuinfo'.IO.lines.first(* ~~ /vendor_id/).contains('GenuineIntel')"

- name="virtual-environment" \
  detect="run('systemd-detect-virt', '-q').exitcode eq 0"

- name="total-ram-gib" \
  detect="('/proc/meminfo'.IO.lines.grep(/MemTotal/).first.words[1] / 1024 / 1024).ceiling"
```

Other settings then reference these by name in their `default-value` logic:

```kdl
- name="intel-microcode" default-value="`intel-cpu`" {
    arch-packages "intel-ucode"
}
```

Detected values are **immutable** for the rest of the session. They're observed once, then frozen.

## Dialogs and installation steps

`installation-steps.kdl` defines the user-facing dialog flow. Each step has a `type`:

| Type | Behaviour |
| --- | --- |
| `procedure` | Calls a Raku function in the installer. The function name matches the step `name`. Use sparingly — most logic should live as data here. |
| `ask-for-setting` | Text-input prompt for a single setting. `validation` is one of `name` (the rule for user names), `integer` and `number`; the installer passes over any other value without a word, also in the ISOs already published, so a rule of another kind goes into `extra-validation`, a Raku predicate on `$_`, which every installer evaluates. Where an input breaks it, the box shows the line `Your input does not pass the validation:` and the expression, with the step's name in place of `$_`, such as `<Host Name>`, and nothing else, so the `instruction` should state the rule in words as well. The font of the installer's console lacks characters such as `∈`, so the expression is written in ASCII, such as `50 <= $_ <= 2000`. |
| `ask-for-yes-no` | Yes/No prompt. Result becomes 0 (yes) / 1 (no). |
| `radiolist` | Mutually exclusive choice. The contained settings (those whose `dialog-name` matches the step's `name`) become rows. |
| `checklist` | Multi-select. Same matching rule as `radiolist`. |
| `categories` | Submenu: lists nested steps inside `categories { … }`. |

A `dialog-name` in a setting must match a step's `name` for the setting to appear in that dialog. Settings without `dialog-name` are *internal* — no UI, no help, but full power to install packages and contribute scripts. Use them whenever a setting is computed from others, never user-chosen.

### Common idioms

A **purely conditional package install**, no UI:

```kdl
- name="install-virtualbox-guest-extras" \
  default-value="`virtualbox`" {
    arch-packages "virtualbox-guest-utils"
}
```

A **user-visible toggle** that defaults from a profile:

```kdl
- name="install-cpp-dev" \
  dialog-name="Development Tools and Libraries" \
  short-description="Install C++ development packages" \
  long-description="Install $packages." \
  spdx-identifiers="" \
  default-value="`profile-developer`" {
    arch-packages "cmake" "gcc" "clang" "gdb"
}
```

A **dependent fix-up** triggered by a combination:

```kdl
- name="fix-cosmic-for-vms" \
  default-value="`install-cosmic AND virtual-environment`" {
    login-commands \
      #"if [[ "$DESKTOP_SESSION" == "cosmic-ditana" ]]; then"# \
      "    export LIBGL_ALWAYS_SOFTWARE=1" \
      "fi"
}
```

## Files: deploying configs

The `files` array maps target-system absolute paths to source paths under `folders/`:

```kdl
files "/etc/foo.conf"  →  copies folders/etc/foo.conf to /mnt/etc/foo.conf
```

Rules:

1. **The path must point to a single file**, not a directory. The installer uses `cp` without `-R`. The validator rejects directory references.
2. **Every file under `folders/` must be referenced by at least one setting.** Unreferenced files are flagged as errors. (Add the file to a setting's `files`, or remove it.)
3. **Files are only copied when the setting is enabled** (i.e. `current-value` is truthy). A setting with `default-value=#false` ships nothing unless the user enables it.
4. **Special targets:**
   - Anything under `/etc/skel/...` becomes part of every new user's home directory at user creation time. **Modify these via `early-chroot-script`, never `chroot-script`** (the user is created between those two phases). The validator enforces this.
   - Files at compositor-specific paths (e.g. `/usr/share/cosmic/...`, `/etc/xdg/...`) are global, applied at chroot stage.
5. **A file arrives with the mode of the checkout.** git records no mode but the executable bit, so a file has the mode that the umask leaves in the checkout from which the CI packs the archive of the configuration: under its umask 022, the installer copies a file as 0644, or as 0755 where it is executable. A file that needs another mode gets it from a `chmod` in the `chroot-script` of the same setting. Every file in `/etc/sudoers.d/` needs 0440: sudo reads one with 0644 as well, but `visudo -c` reports it as `bad permissions, should be mode 0440` at every check. The validator demands the `chmod 440` there.

## Files pacman never extracts

A setting prevents pacman from extracting specific files from a package, both currently and in all future transactions, by calling `/usr/lib/ditana/no-extract` inside its `chroot-script`, supplying the reason and the patterns as arguments. It ships the helper in its own `files` as well, because the installer copies only the files associated with enabled settings:

```kdl
files "/usr/lib/ditana/no-extract"
chroot-script #"/usr/lib/ditana/no-extract "Why pacman leaves these files out, and how to get them back." 'usr/share/foo/bar*'"#
```

The helper inserts each pattern that `/etc/pacman.conf` has not yet included as a `NoExtract` entry immediately below `#NoExtract` within the `[options]` section, or directly below `[options]` if that line is missing, with the justification given as a comment line positioned above them. Every pattern thus appears exactly once, regardless of how many settings refer to it or the order in which they do. The reason must not follow the patterns on the same line: pacman does not recognize comments at the end of a line and would interpret them as further patterns. `pacstrap` and the following transactions execute before any `chroot-script`, hence the helper also deletes the matching files that installed packages had already written to disk; later upgrades then omit them automatically.

A pattern adheres to pacman’s rules: `fnmatch` compares it without flags, so `*` also matches `/`, using the path inside the package, which has no leading slash; the list is read from the end, the first pattern that matches determines the outcome, and a leading `!` converts it into an exception. An exception has no effect on a pattern that was already entered by an earlier call: each call inserts its lines above the existing ones, so pacman, reading from the end, reaches the earlier pattern first; within a single call, an exception must come after the pattern it exempts from. Each pattern must match files from exactly one package, which the validator checks against the current repositories.

### localsearch never runs

GNOME’s file indexer localsearch (formerly Tracker) constitutes a hard dependency for nautilus, gnome-music, and gnome-photos, and nautilus aborts without its GSettings schema, so the package stays installed. `block-localsearch` keeps it from ever executing, even after updates: pacman refrains from extracting its D-Bus services, its systemd user units, or its autostart entry. Consequently, nautilus performs file name searches exclusively, and GTK file dialogs revert to their own search mechanism.

To allow localsearch on an installed system, delete the comment line regarding it from `/etc/pacman.conf` together with the `NoExtract` lines that come after it, and run `sudo pacman -S localsearch`, which extracts the files again.

## Portals under niri

niri gets the ScreenCast and Screenshot portals exclusively via `xdg-desktop-portal-gnome`: its own `niri-portals.conf` lists `gnome` as the primary choice, and `xdg-desktop-portal-gtk` provides neither. Absent `xdg-desktop-portal-gnome`, browsers (for Meet, Teams, or Jitsi), OBS, and every other application locate neither portal, causing screen sharing to fail. `install-niri` therefore installs `xdg-desktop-portal-gnome` alongside `wireplumber`: ScreenCast requires an active PipeWire session managed by a session manager, and `wireplumber` is otherwise accessible solely through the `install-audio` option, which can be deselected in the installer.

`xdg-desktop-portal-gnome` depends on nautilus and delegates its file chooser to it, despite the file manager selected during installation being Thunar, COSMIC Files, or none at all. Ditana consequently configures two aspects differently than the packages do:

- `install-niri` ships `/etc/xdg/xdg-desktop-portal/niri-portals.conf`, where the `[preferred]` section contains only `org.freedesktop.impl.portal.FileChooser=gtk;`. xdg-desktop-portal 1.22 reads it on top of niri’s own file in `/usr/share/xdg-desktop-portal/`, ensuring the file chooser comes from `xdg-desktop-portal-gtk`, while every other interface is directed to wherever niri sends it.
- pacman never extracts the D-Bus service of nautilus for `org.freedesktop.FileManager1`, located at `usr/share/dbus-1/services/org.freedesktop.FileManager1.service`, nor its launcher, `usr/share/applications/org.gnome.Nautilus.desktop`. With the service, Nautilus would take over "Show in folder" under niri and Wayfire, in place of Thunar or COSMIC Files: its file sorts before Thunar’s, and dbus-broker takes the first. The launcher would otherwise introduce a second file manager into the menus.

nautilus carries localsearch with it, which `block-localsearch` prevents from executing (refer to *localsearch never runs*).

To enable `xdg-desktop-portal-gnome` to supply the file chooser within niri once more, remove `/etc/xdg/xdg-desktop-portal/niri-portals.conf`. To get the two files of nautilus back, eliminate the comment line regarding them in `/etc/pacman.conf` together with the `NoExtract` lines that follow, then execute `sudo pacman -S nautilus`.

## Portals under Wayfire

Wayfire's own `wayfire-portals.conf` in `/usr/share/xdg-desktop-portal/` specifies `default=wlr;*`: `xdg-desktop-portal-wlr` serves ScreenCast and Screenshot, while the `*` hands every interface that wlr does not support to the alphabetically first installed portal capable of providing it. When COSMIC is present alongside, as it is by default, that portal becomes cosmic for FileChooser, Access, and RemoteDesktop, yet `xdg-desktop-portal-cosmic` crashes immediately upon launch under Wayfire due to its dependency on `ext_foreign_toplevel_list_v1`, which Wayfire only exposes via the `ext-toplevel` plugin; as a result, Qt and Flatpak file dialogs fail to appear entirely. With `xdg-desktop-portal-gnome` installed – a package included by `install-niri` – the `*` also hands Notification and numerous other interfaces to gnome, whose Notification reports success outside GNOME Shell but discards the notification.

`install-wayfire` therefore ships `/etc/xdg/xdg-desktop-portal/wayfire-portals.conf`, which xdg-desktop-portal 1.22 reads on top of Wayfire's native configuration. Its `default=wlr;gtk;` sends ScreenCast and Screenshot to wlr and every interface implemented by `xdg-desktop-portal-gtk` to gtk, while its `org.freedesktop.impl.portal.Secret=gnome-keyring;` sends Secret to `gnome-keyring`. No interface is sent to gnome or cosmic. Inhibit stays `none`, as in Wayfire's own file; the file repeats that line, since its `default` would otherwise hand Inhibit to gtk. Whatever remains unspecified falls through to Wayfire's own file and its `*`, so each interface that neither wlr nor gtk implements is set to `none`: Background, Clipboard, GlobalShortcuts, InputCapture, RemoteDesktop, Usb, and Wallpaper. Settings is the exception: xdg-desktop-portal 1.22 collects its portals from every configuration file, even one that explicitly names Settings, so cosmic and gnome follow gtk in this case. Settings queries each of them separately, and one that crashes simply drops out.

To route the portals under Wayfire as Wayfire's native file does, remove `/etc/xdg/xdg-desktop-portal/wayfire-portals.conf`.

## Portals after a change of desktop

xdg-desktop-portal examines `XDG_CURRENT_DESKTOP` solely at startup and keeps its routing until termination. With lingering, enabled by default via `configure-lingering`, the user manager outlives a logout, and the portal with it: `xdg-desktop-portal.service` is only `PartOf=graphical-session.target`, and XFCE never activates that target. Consequently, a portal launched during an XFCE session would continue routing as it did under XFCE in a later niri session, causing ScreenCast to route to wlr rather than gnome until the next reboot. The same applies to a nautilus initiated via D-Bus: dbus-broker starts it as a transient unit that is not bound to the session, thus it persists with the old environment and keeps `org.freedesktop.FileManager1`.

`install-desktop-environment` therefore stops within its `login-commands` the portal frontend `xdg-desktop-portal.service`, the user units of the portal backends, `xdg-desktop-portal-gtk.service`, `xdg-desktop-portal-gnome.service`, `xdg-desktop-portal-wlr.service` and `org.freedesktop.impl.portal.desktop.cosmic.service`, and the transient units `dbus-*-org.gnome.Nautilus@*.service` and `dbus-*-org.freedesktop.FileManager1@*.service`. dbus-broker names a transient unit based on the D-Bus name via which it was started: a nautilus started through `org.freedesktop.FileManager1` runs as `dbus-:1.2-org.freedesktop.FileManager1@0.service`, which the first pattern fails to capture. Its service for that name appears after it has been restored as outlined in *Portals under niri*, or when nautilus is installed without `install-niri`. The second pattern also matches another file manager that dbus-broker starts through that name as a transient unit. These directives execute on every desktop before its session starts, and the next call starts each of them again with the environment of the new session. Each unit has a dedicated line: `systemctl` puts the units from one call into a single transaction, and a unit whose package is not installed, such as `xdg-desktop-portal-wlr` on a system lacking Wayfire, makes the entire transaction fail, thereby preventing even the currently running units from being stopped.

## Notifications after a change of desktop

Each desktop has a notification daemon of its own: xfce4-notifyd under XFCE, mako under niri and Wayfire, and cosmic-notifications under COSMIC. The user units of the first two, `xfce4-notifyd.service` and `mako.service`, both declare `BusName=org.freedesktop.Notifications`, and systemd loads only one unit per bus name: for as long as one of them is loaded, even as failed, it refuses the other with `Two services allocated for the same bus name`. xfce4-notifyd ends with status 1 once X is gone, so its unit fails at every logout from XFCE, and with lingering, enabled by default via `configure-lingering`, the user manager outlives the logout and keeps the failed unit loaded. Consequently, in a later niri or Wayfire session, mako could not start until the next reboot, and no notification arrived, whether from `notify-send` or from `/usr/lib/ditana/notify-desktop`. `mako.service` stays failed in the same way where mako crashed or could not read its configuration. XFCE shows notifications even then, if only by a detour: the PulseAudio plugin of its panel sends a query to the bus name at the start of the session, and dbus-broker starts `mako.service` for it. Without `WAYLAND_DISPLAY`, the `ExecCondition` of that unit fails, which leaves it inactive instead of failed, and systemd unloads it, so that `xfce4-notifyd.service` starts. Where the panel lacks that plugin, systemd refuses `xfce4-notifyd.service`, and the autostart entry of xfce4-notifyd runs the daemon without the unit. cosmic-notifications has no unit; `cosmic-session` starts it itself.

`install-desktop-environment` therefore also stops both units within its `login-commands`, on every desktop before its session starts, and then resets them with `systemctl --user reset-failed`, since a stop leaves a failed unit failed. Once reset, a unit is unloaded, and the daemon of the new desktop starts: xfce4-notifyd along with XFCE, mako at the first notification. Each stop has a dedicated line for the same reason as those of the portals. `xfce4-notifyd.service` comes first, being the one that a logout leaves behind: while it is loaded, systemd refuses `mako.service` even for a stop, and writes that to the journal as an error.

## The taskbar under niri

waybar reads `~/.config/waybar/config.jsonc`, which `install-waybar` ships for niri and Wayfire alike. Its taskbar, `wlr/taskbar`, shows the windows of every workspace, since the protocol behind it tells nothing of workspaces. niri therefore starts waybar with `-c` on `~/.config/waybar/niri.jsonc`, which `install-waybar-niri` ships together with the package `niri_window_buttons` from the Ditana repository wherever both `install-niri` and `install-waybar` are selected. The package depends on waybar, so a system whose answer file leaves out `install-waybar` gets neither, and niri has no bar there, as before. This file includes `config.jsonc` and puts `cffi/niri_window_buttons` in the place of `wlr/taskbar` in `modules-center`: a button for each window on the active workspace, showing only its icon. A left click focuses the window and a middle click closes it; a double click does no more than a click, and the mouse wheel leaves windows and workspaces alone. Where both files set an option, waybar takes the one of the file that includes the other, so `niri.jsonc` holds nothing but the difference, and every change to `config.jsonc` reaches both desktops. Wayfire starts waybar without arguments and gets `config.jsonc`. How waybar is started settles which file it reads: nothing has to find out at runtime which desktop it is, and no file is swapped.

The window buttons give way to the rest of the bar (`fill_available_width`); without that, the module takes a fixed width, 1200 pixels by default. `style.css` keeps room for four of them all the same, in the min-width of `.modules-center scrolledwindow`: with Ditana's launchers on the left, the bar of a laptop 1366 pixels wide had no room left for a single window, and that of one 1920 pixels wide none for a third. Where the bar is too narrow, the buttons lie over the launchers, as the taskbar of Wayfire does. With fewer than four windows, the rest of that room stays empty, and where it lies over launchers, they take no click there, even with no window open: on a bar 1366 pixels wide, the last three launchers.

`waybar-display-scale`, which fits the bar to the largest display, sizes the icons of the window buttons in `niri.jsonc` along with everything else, and the room for four of them in `style.css` along with the icons. It leaves `min_button_width` and `max_button_width` as they are: the module heeds them only with the titles shown, and then they are the user's. Where it restarts waybar, it does so with the arguments that waybar was running with.

## Sorted workspaces under niri

`enable-niri-workspace-sorting`, an option below Niri in the dialog *Desktop Environment*, has niri keep its workspaces sorted and tidy. It is off by default. Selected, it ships `~/.config/niri/workspace-sorting.kdl` and adds a line to the end of `~/.config/niri/config.kdl` that includes this file, whose key bindings then replace those that `config.kdl` gives to the same keys. Otherwise every key binding is niri's own, none of the programs below is installed, and niri keeps a named workspace for good, as it does everywhere else. The programs are Python scripts in `/usr/lib/ditana/`:

- `row-order.py` runs for as long as niri does and keeps the workspaces of each monitor sorted by where you typed last. Those marked with a `★ ` in front of their name, which Mod+Shift+N adds or takes away, come before the others. A marked workspace you type into becomes the last of the marked ones and any other workspace the first after them, so that the two you used last stand next to each other. What counts is a key that types or edits text, and a lone tap of Shift, for a workspace you only read in. Swapping two workspaces by hand (Mod+Shift+Page_Up and Mod+Shift+Page_Down) works within the marked ones and within the others; a swap across the two is undone.
- `named-workspaces.py` runs for as long as niri does and takes the name off a workspace whose last window has been closed or dragged away with the mouse, whereupon niri removes it. A workspace whose last window has closed keeps its name while the monitor still shows it, for a window that may open there next, and loses it once the monitor shows another one. One whose last window has been dragged away loses it at once, and where the window was dropped on a workspace that held none before, the name goes along. A name counts as gone once niri no longer reports it: niri drops the request while the screen is locked and answers it as done all the same, so the request goes out again until the name is gone.
- `move-column.py` does the same for the moves by key. Every key that `config.kdl` binds to a move of a column to another workspace or monitor starts it with the same action of niri, and so do Mod+Ctrl+Shift+Page_Up and Mod+Ctrl+Shift+Page_Down, which move the focused column into a new workspace right above or below the current one with niri's `move-column-to-new-workspace-above` and `-below` (niri-git r322 and later). Where the move empties a named workspace, the name goes along to a workspace that held no window before, the new one included, or else goes away.

`niri_state.py` is what they have in common: niri's workspaces and windows, read from its socket. The list of hotkeys on Mod+F1 shows the new keys. Where something goes wrong, the two programs that keep running say so in the journal, which `journalctl -t row-order -t named-workspaces` shows.

**What `row-order.py` learns about your typing.** It asks niri's accessibility interface, `org.freedesktop.a11y.KeyboardMonitor` on the session bus, to report the keyboard, as a screen reader does. niri then sends it every key press, before it looks at its own key bindings, and whatever the key is meant for: a password typed into a window or at the lock screen is among them. `row-order.py` reduces each one on arrival to whether it counts as typing, keeps only in which workspace that was, and lets go of the event at once rather than at the next key. It stores, logs and passes on neither keys nor characters, and an error that could quote one is logged by its kind alone. It writes no core dump, which would hold the key typed last: the process is not dumpable, and its limit for a core file is 0, also in the Developer profile, which leaves core dumps on. niri sends the key presses to the program that asked for them and to no other, but it grants that to any program of the user, whether this option is selected or not.

**Workspaces declared in `config.kdl`.** niri does not tell whether a workspace got its name in the running session or from a line such as `workspace "chat"` in `config.kdl`, but a declared workspace has its name when it first appears, at niri's start or when niri loads a configuration that declares it, whereas niri creates every other workspace without a name. `named-workspaces.py` leaves a workspace alone that carries a name when it first sees it, so that a rule such as `open-on-workspace "chat"` still finds it after its last window has closed or been dragged away, and keeps its name when the last window of another named workspace is dropped there. A workspace named before `named-workspaces.py` started counts as declared as well. It notes the ids of the declared workspaces in a file beside niri's socket, `declared-workspaces.<socket>.json` in the runtime directory of the user, and `move-column.py` leaves them alone just as well: a declared workspace whose last window a key moves away keeps its name and passes it on to none, and one that gets the last window of another named workspace keeps its own name, while the other one loses its name all the same. Before `named-workspaces.py` has written the file, and where it does not run, `move-column.py` takes no workspace for a declared one. The file goes once niri is gone. The `config.kdl` of the skeleton declares none.

**Afterwards.** To turn the sorting off on an installed system, remove the line `include "workspace-sorting.kdl"` from `~/.config/niri/config.kdl` and log in again. To turn it on, copy the files that the setting names from `folders/`, those under `/etc/skel/` into the home directory, install `python-jeepney`, add that line at the end, and log in again.

## Scripts: lifecycle and interpolation

Each setting can contribute lines to any of the lifecycle phases. They're concatenated in undefined order from all enabled settings, then executed.

### early-chroot-script

Runs in the chroot **before** the user is created. The only place that can modify `/etc/skel/` and have those changes propagate to the user's home directory.

```kdl
early-chroot-script \
  #"sed -i 's|@@KEYBOARD_DELAY@@|'"$KEYBOARD_DELAY"'|' /etc/skel/.config/foo/bar.xml"#
```

### chroot-script

Runs in the chroot **after** the user is created. Use for system-level configuration (services, sysctl, /etc files outside /etc/skel).

```kdl
chroot-script "systemctl enable foo.service" \
              "echo 'kernel.foo=1' >> /etc/sysctl.d/ditana.conf"
```

The validator rejects `/etc/skel/` references in this field — that's almost always a bug.

### root-script

Runs **once after first reboot** as root, via `ditana-initialize-system.service`. Use for actions that need a fully-booted system.

```kdl
root-script #"echo "Setting up X..."# \
            "do-something-that-needs-running-services"
```

### first-login-commands / first-login-scripts

`first-login-commands` are inline shell lines, run once, on the user's first desktop login. `first-login-scripts` are paths to executables (under `folders/`) sourced once. Both are deleted-after-success via a marker file.

```kdl
first-login-commands "git config --global init.defaultBranch main"
first-login-scripts  "/usr/lib/ditana/some-onetime-setup"
```

### login-commands / login-scripts

Same shape as the first-login variants but run on **every** login.

```kdl
login-commands "if command -v diffuse &> /dev/null; then" \
               "    export DIFFPROG=diffuse" \
               "fi"
```

### Raku interpolation in script entries

Inside `chroot-script`, `early-chroot-script`, `root-script`, `first-login-commands`, and `login-commands`, a line wrapped end-to-end in backticks is **Raku-evaluated at script generation time**:

```kdl
chroot-script "`USER_NAME={Settings.instance.get('user-name')}`"
```

The mechanism: the wrapping `\`...\`` strips the backticks; the inner string is wrapped in `qq«...»` and `EVAL`d. So:

- `{ … }` runs Raku code and inserts its result. `{Settings.instance.get('keymap-layout')}` becomes the keyboard layout string.
- `$variable` and `@array` interpolate Raku variables (rarely used here).
- The line is the **entire** Raku expression — backticks must wrap the *whole* line.

A line **without** wrapping backticks is passed verbatim to the bash script.

### `first-login-scripts` / `login-scripts` are NOT interpolated

These two fields contain **paths**, not commands. No Raku interpolation is performed on them. If you need parameterization in a script, write it inside the script and use bash variables.

### Two ways to inject a setting's value

There are two equivalent paths to get a setting into a chroot script:

**Method A — Raku interpolation at generation time** (preferred for one-off, local use):

```kdl
chroot-script "`sed -i 's|@@DELAY@@|{Settings.instance.get('keyboard-delay')}|' /etc/foo`"
```

The script that ends up executing in the chroot is already substituted. No env-var setup needed.

**Method B — Bash environment variable at execution time** (preferred when the value is also used by other code in the chroot):

```kdl
- name="keyboard-delay" required-by-chroot=#true ...
```

```kdl
chroot-script #"sed -i 's|@@DELAY@@|'"$KEYBOARD_DELAY"'|' /etc/foo"#
```

The setting must declare `required-by-chroot=#true`. The installer writes `KEYBOARD_DELAY="..."` into a settings file that the chroot script sources. Variable name = setting name, uppercased, dashes → underscores.

Use Method B when the value appears in many scripts or when the chroot install script also needs it. Use Method A for local, focused substitutions where coupling to a global env is unwarranted.

## Autostart entries

```kdl
autostart {
    - "XFCE;" "/usr/lib/ditana/xfce-first-login"
    - "" "/usr/bin/some-tool"
}
```

Each entry is a `[OnlyShowIn, ExecPath]` pair. The first item becomes the `OnlyShowIn=` field of the generated `.desktop` file (empty = show in all DEs); the second is the executable path. The installer generates `ditana-<basename>.desktop` files in `/etc/xdg/autostart/`.

## MIME defaults

```kdl
mime-defaults {
    - "thunar.desktop" "inode/directory"
    - "vlc.desktop" "audio/mpeg" "audio/ogg" "video/mp4"
}
```

Each entry is `[desktop-file, mime-type, mime-type, …]`. The installer aggregates these across all enabled settings and writes a system-wide `mimeapps.list`.

## Quoting reference

Putting all the layers together:

```kdl
chroot-script "`sed -i 's|@@FOO@@|{Settings.instance.get('user-name')}|' /etc/x`"
```

Layers, outermost to innermost:

1. **KDL string** `"…"` — what the parser sees as the value of one `chroot-script` line.
2. **Raku interpolation** `\`…\`` — the line is `EVAL`d as Raku code at script-generation time.
3. **Raku qq-string** — `{ … }` interpolates Raku, `$x`/`@x` interpolate variables.
4. **sed** `s|…|…|` — note the pipe separator chosen because `/` would clash with paths.
5. **sed quoting** `'…'` — single quotes prevent the bash script from expanding `$` inside the sed argument.
6. **Bash** — receives the fully-substituted line as an instruction.

If you find yourself fighting quotes, switch to a raw KDL string `#"..."#` to avoid escaping `"` and `\`. If the line is meant for **bash variable substitution at runtime** rather than Raku-substitution at generation time, drop the outer backticks and use the `required-by-chroot` mechanism instead.

## Pitfalls and gotchas

A condensed list of things the validator catches — or that bite you the first time you contribute:

1. **`/etc/skel/` in `chroot-script`** — Use `early-chroot-script`. The validator enforces this.
2. **Boolean / numeric literals in backticks** — `default-value="\`true\`"` is wrong; write `default-value=#true`. Same for integers.
3. **Misspelled setting reference** — Caught at commit time by `validate-logic.py`'s setting-existence check.
4. **Backticks where you wanted bash variables (or vice versa)** — Backticks = Raku interpolation at generation time; `$VAR` = bash variable at runtime, requires `required-by-chroot=#true` on the source setting.
5. **Order assumptions across settings** — Within a phase, scripts run in undefined order. Never write `setting A's chroot-script line foo before setting B's chroot-script line bar`.
6. **Unreferenced files in `folders/`** — Every file must be in some setting's `files` array. The validator lists orphans.
7. **Directory in `files`** — The installer copies single files; directory entries are rejected.
8. **`first-login-scripts` are paths, not commands** — Don't put inline shell here; that's `first-login-commands`.
9. **No interpolation in script paths** — Raku interpolation is only applied to *-commands and *-script (chroot/early-chroot/root) fields.
10. **Tilde / `$HOME` in chroot phases** — There's no logged-in user yet. Refer to absolute paths or `/root`.
11. **Forgetting the closing backtick** — Caught at commit time by `validate-logic.py`'s backtick-balance check across `default-value`, `available`, and the script-list fields.
12. **The `.[0]` indexing pattern** — Some accessors index `[0]` into nested arrays (e.g. `setting.arch-packages[0]`). This is an artifact of the JSON shape. You generally won't write this code, but if you do, look at neighbouring code for the pattern.

## Validation

Three pre-commit hooks guard quality:

1. **kdlfmt** — KDL syntax check. Locally optional (skipped when `kdlfmt` is not installed); in CI, skipping it constitutes an error (refer to *Checks that cannot run everywhere*).
2. **JSON Schema validation** — The KDL is converted to JSON via `json-kdl-converter`, then validated against `ditana-schema.json`. This catches misspelled field names, wrong types, and unknown properties.
3. **`validate-logic.py`** — Cross-cuts the data:
   - Files referenced by settings must exist and not be directories.
   - All files in `folders/` must be referenced by some setting.
   - `chroot-script` lines must not touch `/etc/skel/`.
   - Every shell snippet (in any `*-script` or `*-commands` field, plus standalone scripts in `first-login-scripts`/`login-scripts`) must pass `bash -n` and `shellcheck`.
   - Every backtick-wrapped string is balanced — across `default-value`, `available`, and all script-list fields.
   - Every setting name referenced from a logical expression in `default-value` or `available` exists. Catches typos that would otherwise crash at install time.
   - Every `extra-validation` is written in ASCII. Where an input breaks the rule, the box shows the expression on the installer's console, and the Terminus fonts of the console lack `∈` and `∉`, which would appear as a replacement character.
   - The box that a step shows where an input breaks its `extra-validation` shows the whole expression. The box keeps its size, 70 by 11 characters, however long the expression, and `dialog` leaves out the rows that do not fit and shows no more of them than a percentage in its frame. The real `dialog` draws each box in `tmux`, as the installer does, with the title, size and text that `ask-for-setting` gives it, the step's name with blanks for its hyphens in place of `$_`, and the check reads the expression back from the screen. It skips where `dialog` or `tmux` is missing; the workflows install both.
   - Both steps that ask for `host-name`, the one at the top for `profile-developer` and the one under *Advanced Settings*, check it with the same `extra-validation` and no `validation`, and end their text with the same paragraph, which states the rule in words. A computer name has 1 to 63 characters, each a lowercase letter from a to z, a digit or a hyphen, neither the first nor the last a hyphen, and consists neither of digits only nor of `0x` followed by hexadecimal digits, since `ping 1234` and `ping 0xcafe` read such a name as an address. `validation="name"` is the rule for user names: it lets an underscore through and refuses a leading digit and more than 32 characters. The installers in the ISOs already published pass over a value of `validation` they do not know without a word, whereas every installer evaluates `extra-validation`. The real `raku` evaluates the rule as the installer does, with each name as `$_`, on names that pin it down: the shape `generate-host-name` makes up, a leading digit, a single character, digits with a hyphen, `0x`, `0xford` and `a0x1`, which hold `0x` and are names all the same, two hyphens in a row, 63 and 64 characters, an empty name, digits only, `0xcafe`, an underscore, an uppercase letter, a hyphen at either end, a dot, a blank, and a letter and a digit outside ASCII. A rule that dies on a name fails the check as well. The check skips where `raku` is missing, as in the CI's container.
   - Every program located under `/usr/lib/ditana/` that gets referenced by a waybar module through `exec` or `exec-if` is shipped by `install-waybar`. waybar hides a custom module when its associated helper is absent, so no other component would notice it.
   - Under niri, the bar is that of `config.jsonc` in everything but the taskbar. `niri.jsonc`, merged with `config.jsonc` as waybar merges a file with the one it includes, differs from it only in `modules-center`, where `cffi/niri_window_buttons` stands in the place of `wlr/taskbar`, and in the options of that module: the windows of the active workspace only, no titles, a left click focuses, a middle click closes, and a double click and the mouse wheel do nothing to a window. An option that `niri.jsonc` set without need would go on overruling `config.jsonc` unnoticed. `config.jsonc` itself, the configuration for Wayfire, keeps `wlr/taskbar`. `install-waybar-niri` alone ships `niri.jsonc` and installs `niri_window_buttons`, and it follows `install-waybar` and `install-niri`: the package depends on waybar, and installed along with niri alone, it brought a bar with nothing but the window buttons to a system whose answer file left waybar out. In the Ditana repository, the package installs the module at the path that `niri.jsonc` names: where it is not there, waybar shows the bar without a taskbar. That last part reads the private copy of the file lists and skips along with the checks of the NoExtract patterns against the Ditana repository.
   - Under niri, `style.css` keeps room for four window buttons, each as wide as the `icon_size` of `niri.jsonc` with the padding and the margin of `.niri-window-buttons > button`, and for the pixel that `niri_window_buttons` takes in addition, so that the buttons show even where the launchers leave the bar no room. Without that pixel, four windows overflowed the room, and the scroll arrows that the module then shows widened the taskbar, so that on a crowded bar GTK put it behind the modules on the right.
   - niri starts waybar once, with `-c` on `niri.jsonc` in the home directory, and Wayfire starts it without arguments. The command runs as niri runs it, with a stand-in for waybar that writes down its arguments: niri expands a `~` in the name of a program, but not in an argument, and waybar does not expand it behind `-c` either, so without a shell in between there would be no bar.
   - niri takes its configuration as the installer leaves it in the skeleton, with `enable-niri-workspace-sorting` and without: `niri validate` reads both, as well as the one that results where the installer runs the scripts of the two settings the other way round. Where a configuration has a mistake, niri starts with its built-in one, without Ditana’s key bindings; that one starts `waybar` without `-c`, so the bar is then that of `config.jsonc`, whose taskbar shows the windows of every workspace. CI uses the `niri` from extra for this, as for the portals. The check skips where `niri` is missing.
   - Every program located under `/usr/lib/ditana/` that the niri configuration within the skel calls is shipped: one that `config.kdl` names by some setting, and one that `workspace-sorting.kdl` names by `enable-niri-workspace-sorting` itself. A key bound to a missing program has no visible effect: niri writes the error to the journal when it fails to start the program, and no indication appears on screen.
   - `enable-niri-workspace-sorting` stands in the same dialog as Niri, is available only with `install-niri`, and is off by default. It ships `workspace-sorting.kdl`, the three helpers and the module they share, which no other setting ships, and installs `python` and `python-jeepney`. Its `long-description` says that a program gets every key press through niri’s accessibility interface, passwords included, and that it keeps only in which workspace something was typed; it holds no `★`, which the fonts of the installer’s console lack.
   - Without the option, no line of the niri configuration names any of its files, and the keys it adds are free. With it, niri starts `named-workspaces.py` and `row-order.py` in addition; Mod+Shift+N is bound to `row-order.py`, and Mod+Ctrl+Shift+Page_Up and Page_Down, and Mod+Ctrl+Shift+I and U, to `move-column.py` with niri's moves of a column into a new workspace above and below; every key that `config.kdl` binds to a move of a column or a window to another workspace or monitor runs `move-column.py` with the same action; and every other key does what it does without the option. A key that still moved a column by niri’s own action could leave behind an empty workspace that keeps its name. No key of the option repeats while it is held down, since each repetition would start a program, and the mouse wheel keeps its pause between two steps. The list of hotkeys shows each of the new keys, and niri’s own *Move Column to Workspace Down* and *Up*, under a title; without a title, it would show the bare command.
   - The tests in `tests/` pass, every one of them: `test_row_order.py`, `test_named_workspaces.py`, `test_move_column.py` and `test_niri_state.py` run the helpers that sort and tidy up niri’s workspaces against a stand-in for niri’s socket, which moves, names and removes workspaces as niri does and reports it in the same order, and `row-order.py` against a stand-in for the accessibility interface on a D-Bus bus of its own. No test can reach the session of whoever runs them. They run with `/usr/bin/python3`, as the helpers do, and can be run one by one, as in `python3 -B tests/test_row_order.py`. The tests of how `row-order.py` watches the keyboard skip where `python-jeepney` or `dbus-daemon` is missing. None of the tests is shipped: none lies in `folders/`, and no workflow packs `tests/`.
   - The RAM disk rules for `install-ramdisk` and `install-ramdisk-thunar-bookmark` lie in the skeleton, under `/etc/skel/.config/user-tmpfiles.d/`, ensuring they reach only accounts created from it. The real `systemd-tmpfiles` executes them within a stand-in root, just as `systemd-tmpfiles-setup.service` does in a user manager: for an account with a home directory of `/`, such as greetd's `greeter`, it creates nothing and issues no report, whereas a user created from the skeleton gets the directory `ramdisk` with mode 0700 in the runtime directory, a symbolic link `~/RAMDisk` pointing to it, and a bookmark titled `RAM Disk` in Thunar's side pane. Placed under `/usr/share/user-tmpfiles.d/`, the rules would run in the user manager of every account, causing the greeter to log the error `Failed to create symlink '/RAMDisk': Permission denied` at each boot. `systemd-tmpfiles` disallows the combination of `--root` with `--user`, hence `XDG_CONFIG_DIRS` and `XDG_DATA_DIRS` point its search path into the stand-in root. `TMPDIR` could point to a symbolic link directed at a different disk, and `systemd-tmpfiles` refuses to follow an absolute link unless it is owned by root; the `-` behind the type of each rule causes it to decline silently, returning exit status 0. The checks therefore resolve the path to the stand-in root, and both continue to pass even when that path runs through such a link.
   - Each setting that ships a Python script also installs `python`. Today, `uwsm` brings `python` into every Wayland session, but solely as a dependency of its own, which an update to `uwsm` might remove, and a script whose interpreter is absent then fails without a word on screen.
   - The `waybar-io-pressure` helper operates inside a simulated `/proc` directory structure and must adhere to waybar’s output contract: a single line of JSON only, the warm and hot classes activated exactly at their specified limits, the percentage value rounded half up instead of being cut off, no output generated when no data is available, `/proc/pressure/io` accessed exactly once per invocation, and identical output regardless of the German locale being in use. Locale validation is performed exclusively when a German locale is present; the CI’s container lacks such a locale, so its workflows expect the skip `german-locale`.
   - `waybar-niri-workspaces` reads the event stream from a stand-in for niri’s socket that mimics niri’s behaviour, and each line it produces must conform to waybar’s output contract: the text shows the index of the active workspace on the bar’s output and the index of the last workspace in use there (3/7 with an empty workspace at the top and at the bottom and windows on 2 to 7; the empty one at the top as 1; the one at the bottom only while active; an empty workspace with a name included), per output independently and, without a usable `WAYBAR_OUTPUT_NAME`, for the output currently focused; a name comes after a middle dot, shortened to 24 characters and escaped for Pango; the whole text stands in bold dark grey (`#262626`) on Ditana’s orange (`#ffbb00`), the colour of niri’s focus ring on the active monitor, with a space inside before and after it, as a field within the module’s grey box, whereas the `?` of a failed connection refers to no workspace and stays plain; a backslash in a name or a window title is transmitted verbatim even if followed by an `x`, although waybar 0.15 turns every `\x` in a line into `\u00`; the tooltip presents, for each output, the workspaces that hold windows or carry a name and the active one, each with its windows, in a fixed order and format; the classes `focused` and `urgent` are assigned solely to the bar’s own output; unknown events in the first burst are skipped; nothing is printed before the windows are known, and thereafter only when the line differs; subsequent events update individual entries as niri-ipc’s `EventStreamState` does; `WorkspaceActivated`, `WorkspaceActiveWindowChanged`, and `WorkspaceUrgencyChanged` events naming an unknown workspace have no effect, and neither do `WindowClosed`, `WindowFocusChanged`, `WindowUrgencyChanged`, or `WindowLayoutsChanged` events referencing an unknown window; the module does not display `active_window_id` nor the focus or urgency of a window, so for `WorkspaceActiveWindowChanged`, `WindowFocusChanged`, and `WindowUrgencyChanged` the checks read the helper’s state rather than its output; after a failed or ended connection, the helper displays `?` and attempts reconnection after 1, 2, 4, then every 8 seconds, restarting the sequence at 1 once niri has acknowledged the event stream with `{"Ok":"Handled"}`, while a refusal does not reset the sequence; without `NIRI_SOCKET`, it hides the module and keeps running; and it ends quietly with exit status 0 when waybar closes the pipe.
   - `rename-niri-workspace` operates using stand-ins for niri and rofi on its `PATH` that mimic the actual programs where it matters: the field holds the current name unless the name begins with `-`, which rofi would interpret as an option; emptying the field removes the name, regardless of whether it previously held the current name or user-entered text, whereas an empty field that the dialog could not fill – because its text starts with `-` – retains the name, and the note indicates this; Escape and rofi’s custom keys have no effect, and an unchanged name is not re-sent; a case-only change removes the name before setting it, as niri discards a name already assigned to any workspace, comparing ASCII letters regardless of case; a name already assigned to another workspace triggers the dialog again with the input text and a note naming that workspace and its output; the dialog performs no action if another workspace holds the focus when the user confirms, since niri continues processing its key bindings while rofi is open; and `--` precedes every name sent to niri. A click on the module opens the dialog for the focused workspace, which is the active one of the bar’s output, because niri focuses the output beneath the pointer upon a click; the module does not respond to scrolling, since with `warp-mouse-to-focus` niri places the pointer on the newly focused window after each switch, and the next mouse wheel step would then fall within that window; Mod+mouse wheel and the keyboard shortcuts instead switch workspaces.
   - `waybar-display-scale` operates on stubs and copies of the skel waybar files, never on a live waybar instance: the bar height, taskbar icon dimensions, the icons of the window buttons in `niri.jsonc` (which is absent, and stays so, where niri is not installed) and the room for four of them in `style.css`, launcher icon sizes, and the font size within the first `* {` rule adjust according to the DPI and the width of the first display listed in `display-info` (pinned for five displays, including a laptop panel 1920 pixels wide, where DPI alone proved insufficient to fit one taskbar icon, and one at 162 DPI, where a room in units of the font would hold fewer than four buttons); tray icon sizes, the widths of the window buttons, which the module heeds only with titles shown, the `font-size: 0;` setting for launchers, and font sizes in other rules stay untouched, a later `* {` rule of the user’s own included, even with comments in the way or several rules on one line; waybar is restarted only when a file undergoes modification, and a waybar started by hand or by niri is restarted through the `launch` command designated by `DITANA_LAUNCH_BIN`, with the arguments it was running with, since without its `-c` the bar under niri would show the taskbar of `config.jsonc`; a second execution triggers no further alterations; an empty or unusable `display-info` leaves the files alone, and one lacking a width definition depends entirely on DPI for sizing; `--once` ends with exit code 1 if it cannot write the files.
   - `/usr/lib/ditana/no-extract` operates within a temporary root, on a duplicate of the `[options]` section from Arch’s `pacman.conf` and on another that lacks its `#NoExtract` line, with all settings’ invocations and two of the check’s own calls (one repeating a pattern from each settings call, one with an exception) executed in multiple sequences and each sequence run twice: each pattern appears precisely once in the file, located directly under the reason for the call that entered it, and under `[options]` where `#NoExtract` is missing; the files already placed on disk by an installed package and blocked by the list are gone, while every other file remains, including one that no package installed; before the second run, the packages’ files are restored to disk, and the helper must delete them even though every pattern is already listed by then; and `pacman-conf` reads precisely these patterns back (omitted where `pacman-conf` is absent). Every setting that invokes the helper includes it in its `files`. Every script line of a setting that names `NoExtract` or the helper is reported, regardless of its action, unless it is a `chroot-script` line calling the helper: the checks determine a setting’s patterns solely from such calls.
   - Every file via which localsearch starts, that is, every file the package installs under `usr/lib/systemd/user/`, `usr/share/dbus-1/services/`, or `etc/xdg/autostart/`, conforms to a pattern listed in `block-localsearch`, ensuring that a rename upstream or a new entry point does not allow it to run again without detection. No pattern in `block-localsearch` matches any other file of localsearch, so that no pattern can block the GSettings schema required for nautilus to function, which would otherwise cause nautilus to abort.
   - Every NoExtract pattern introduced by a setting matches files from exactly one package in the current repositories: a pattern with no match is inactive, and one matching files from multiple packages interferes with something it was not intended to block. The repositories are core, extra, and multilib, along with the Ditana repository wherever `/etc/pacman.d/ditana-mirrorlist` is installed. These checks read the file lists from a private copy that `fakeroot` and `pacman -Fy` update on each run, as only root can refresh the system’s databases. The copy stays in `$XDG_CACHE_HOME/ditana-config` (`~/.cache/ditana-config` by default) between runs, so pacman fetches only the lists that changed on the mirror. The checks skip if `pacman` or `fakeroot` is missing, if no network connection is available, or if pacman fails to interpret the mirror’s response, such as the login page from a hotel network, which is then discarded. No process of theirs survives beyond them, not even after a timeout or a failure. Stand-ins for a mirror pin this down: one that serves a list, one that answers with a login page, one that answers nothing, and one that answers 404.
   - `xdg-desktop-portal-gnome` continues to rely on nautilus, and nautilus on localsearch, within the current repositories. The NoExtract patterns for `install-niri` regarding nautilus rest on the first dependency, while those for `block-localsearch` depend on the second, meaning that if either is removed, a second look becomes necessary. The check reads the dependencies from the same private copy of the file lists, which holds the description of each package beside its files, and skips in tandem with the checks against the repositories. Stand-in repositories pin down that only `%DEPENDS%` counts, not the optional, build, or check dependencies listed beside it, that a version constraint is dropped, and that a package present in two repositories is treated as it appears in the first.
   - Every plugin that `wayfire.ini` loads through `plugins` in `[core]` comes from a package that `install-wayfire` installs: in the current repositories, a package listed in the `arch-packages` of `install-wayfire` installs the file Wayfire loads it from, `/usr/lib/wayfire/libNAME.so`. Wayfire leaves out a plugin it cannot load, writes why to its log and starts all the same, so nothing on screen shows that a key binding or an effect is gone. The check sees only whether a package installs the file, not whether the file was built for the Wayfire beside it. It would have stayed silent about `wayfire-plugins-extra` in the Ditana repository, built for Wayfire 0.10 and listed in `install-wayfire`: Wayfire 0.11 could not even load any of the six of its plugins that `wayfire.ini` named, since each needs a symbol that Wayfire 0.11 no longer has, and `dlopen` reports it as an `undefined symbol`. The plugins have since left `wayfire.ini`, and the package `install-wayfire`. A package that only comes along as a dependency of one that `install-wayfire` lists does not count, since any update of that package can drop it. The check reads `plugins` as wf-config does: a `#` that no backslash precedes begins a comment, `\#` stands for `#`, and a line that ends in a backslash goes on in the next one; sample lines pin this down. It reads the same private copy of the file lists and runs only where that copy holds the Ditana repository, from which `install-wayfire` installs packages as well.
   - The actual `/usr/lib/xdg-desktop-portal -v` executes with `XDG_CURRENT_DESKTOP` set to `niri`, `COSMIC`, `XFCE`, and `Wayfire:wlroots` in sequence, and with `XDG_CONFIG_DIRS` directed at a directory containing the files from `folders/etc/xdg/xdg-desktop-portal/`; the lines `Using X.portal for Y`, and `Choosing X.portal for Y as a last-resort fallback`, up to the moment it acquires its bus name, say where each interface is routed. It operates on a private bus that does not reference any directory of service files, preventing any backend from launching, with the system bus pointing there as well, and in an environment built from scratch with its own home and runtime directory, ensuring that nothing from the session running the checks interferes. `XDG_DESKTOP_PORTAL_DIR` would directly name the files, but it disables the layering of configuration files and shows a different routing from that of an installed system. Under niri, ScreenCast and Screenshot are directed to gnome, FileChooser to gtk, and Ditana’s files move FileChooser alone: every other interface follows the same path as a run without them. Under COSMIC and XFCE, gnome.portal has no effect: ScreenCast and Screenshot go to cosmic under COSMIC, FileChooser goes to gtk under XFCE, and no interface goes to gnome under either. Under Wayfire, every interface listed by `wlr.portal` is sent to wlr, Secret is handled by gnome-keyring, and every other interface listed by `gtk.portal` is sent to gtk, except Inhibit; Inhibit and all remaining interfaces are sent to no portal. The check reads the two files rather than relying on an internal list, thus detecting a later `xdg-desktop-portal-gtk` that implements an interface set to `none` in Ditana’s file. For Settings, only the first portal is considered: xdg-desktop-portal places every other installed portal that implements Settings after gtk, including kde when `xdg-desktop-portal-kde` is present. No process from a run persists beyond it, even though `dbus-run-session` leaves the bus and xdg-desktop-portal running when it is itself stopped. The checks use the portal packages installed on the machine and skip when one is missing; the workflows install them, so that the daily run notices an Arch update altering the routing. They install `niri` from extra, so CI checks the `niri-portals.conf` in extra rather than the one in `niri-git`, which Ditana installs: a change in `niri-git` becomes visible only after it reaches extra.
   - `install-niri` continues to install `xdg-desktop-portal-gnome` and `wireplumber`, and calls `/usr/lib/ditana/no-extract` for the D-Bus service of nautilus for `org.freedesktop.FileManager1` and for its launcher. The routing checks take the portal packages from the machine, not from `install-niri`, so they would not notice if one of these were absent from `niri.kdl`.
   - `install-wayfire` continues to install `xdg-desktop-portal-wlr` and to ship `/etc/xdg/xdg-desktop-portal/wayfire-portals.conf`, `install-niri-or-wayfire` continues to install `xdg-desktop-portal-gtk`, and `install-desktop-environment` continues to install `gnome-keyring`. The routing checks take the portal packages from the machine and the file from `folders/`, whichever setting ships it, so they would not notice if one of these were absent from its designated setting.
   - `install-desktop-environment` stops `xdg-desktop-portal.service`, every user unit installed by `xdg-desktop-portal-gtk`, `xdg-desktop-portal-gnome`, `xdg-desktop-portal-wlr`, and `xdg-desktop-portal-cosmic` according to their repository file lists, and the transient units of nautilus under both of its D-Bus names, `dbus-*-org.gnome.Nautilus@*.service` and `dbus-*-org.freedesktop.FileManager1@*.service`, each via an individual `systemctl --user stop` command that names that unit exclusively; omitting `--user` would target the system’s manager, which runs no portal. The check splits every `login-commands` line into its constituent commands at `;`, `&&`, `||`, and `|`, ensuring that a stop followed by `|| true` still names its unit alone. Only a command that always runs counts: a stop after `&&` or `||` runs only depending on how the command before it ends, and is treated as missing. In the repositories, `xdg-desktop-portal` continues to install `xdg-desktop-portal.service`, and each of the four backends installs a user unit: a backend without one would run as a transient unit of dbus-broker that no line stops. nautilus installs no user unit: if it were to introduce one, its D-Bus services would most likely name it with `SystemdService=`, just as the portal backends name theirs, and a nautilus launched through D-Bus would then run under that unit instead of the transient units that its lines stop. The file lists come from the same private copy as used for the NoExtract patterns, and these parts skip along with those checks.
   - `install-desktop-environment` stops `xfce4-notifyd.service` and `mako.service`, each via an individual `systemctl --user stop` command that names that unit exclusively, and resets each of them after its stop with `systemctl --user reset-failed`: without the reset, a unit that failed in one session keeps the notification daemon of the next desktop from starting. The reset of `xfce4-notifyd.service` comes before the stop of `mako.service`. As with the portals, only a command that always runs counts. `install-xfce`, `install-niri-or-wayfire`, and `install-cosmic` continue to install `xfce4-notifyd`, `mako`, and `cosmic-notifications`: another notification daemon would need lines for its own unit. In the repositories, the first two packages install these units and no other user unit, and `cosmic-notifications` installs none; this part reads the same private copy of the file lists and skips along with the checks against it.
   - Every file a setting puts into `/etc/sudoers.d/` ends up with mode 0440, the mode `visudo -c` demands. A file from `files` arrives with the mode of the checkout, and one that a `chroot-script` line creates with `>`, `>>` or `>|` gets the mode the umask leaves, so each needs a `chmod 440` in the `chroot-script` of the same setting, after the line that creates the file. The check reads the commands of each line in their order: a `chmod` counts only where it always runs, not after `&&` or `||`, and only with an octal mode, and the check reads a word such as `-r` or `-w,o+w` as chmod does, as a mode and not as an option; a write to a file that already exists leaves its mode alone. A `chmod` in another setting would run in no defined order relative to the file, or where the file does not exist, and fail under the `set -e` of the installer, so a `chmod` or `chown` of a file the setting neither ships nor writes is reported, and so is every other line that names a file in `/etc/sudoers.d/`, such as a `tee` or a line in another script field, since the check could not tell the mode it leaves. The check follows a file only by a name that stands in the line, so it also reports a line that names the directory alone, as `cp x /etc/sudoers.d/`, `install -t /etc/sudoers.d` and `cd /etc/sudoers.d` do, and a file whose name a variable, Raku code or an escape fills in, such as `$N`, `${N}` or `"$N"`, or `{…}` in a line in backticks; a quoted part of a name belongs to it, as bash reads it. Probe settings pin down what the check counts.
   - sudo reads every file a setting puts into `/etc/sudoers.d/`. No such file has a name that contains a dot or ends with `~`: sudo skips such a file without a word. Every file a setting ships there passes `visudo -c -f`, which checks its syntax as sudo reads it, without root, and not its owner and mode, which in the repository are those of the checkout. A syntax error would reach every new installation, where sudo, since 1.9.3, discards the line from the error to its end, and an older sudo refuses to run at all. Probe files pin down that the check reports a syntax error and an unknown `Defaults` entry, but not the mode 0644. The syntax check skips where `visudo` is missing; the CI's container has it through `base-devel`.
   - `/usr/lib/ditana/zpool-maintenance`, which `ditana-zfs-trim.timer` runs weekly for `enable-zfs-trim` and `ditana-zfs-scrub.timer` monthly for `enable-zfs-scrub`, runs with stand-ins for `zpool` and `systemctl` on a `PATH` that holds nothing else but `bash`. For every pool that `zpool list` shows, it starts `zfs-trim@POOL.service` or `zfs-scrub@POOL.service` of zfs-utils with `--no-block`, so that the pools run at the same time, under the pool's name as it stands: those units hand their instance name to zpool unescaped, and `systemd-escape` would turn a dash into `\x2d`. It leaves out a pool with one line naming the reason: where the pool's user property `org.ditana:trim` or `org.ditana:scrub` is `off`; where its health is neither ONLINE nor DEGRADED or it is imported read-only, and then it asks zpool nothing more about it, since nothing zpool could tell about its drives or its scans would take it back in; at a trim, where a drive that `zpool trim POOL` covers (every leaf of the vdev tree, a hot spare that has stepped in for a drive included, but no cache device and no spare that has not stepped in) does not support TRIM or is OFFLINE, FAULTED, UNAVAIL or REMOVED, naming each such drive once, since `zpool trim POOL` fails on it, on a drive without TRIM since OpenZFS 2.4 even where the other drives have it (openzfs/zfs#18181), and where `zpool remove` is evacuating a vdev of the pool or a RAID-Z vdev of it is being expanded, during which ZFS trims no drive below that vdev; and at a scrub, where a resilver, a rebuild or an error scrub (`zpool scrub -e`), running or paused, is in progress, during which ZFS starts no scrub. For a cache device, a spare that has not stepped in and the root of a pool without `feature@vdev_zaps_v2`, which have no ZAP and so no properties, `zpool get ... all-vdevs` prints no values but writes a line to stderr for each property it asks, and still ends with 0; those lines stay out of the journal, while any other line from zpool reaches it, and one from `zpool get` counts as a failure also where zpool ends with 0, as for a drive detached while zpool asks about it. A pool name with a blank, which a unit name cannot hold, and a failing or killed `zpool` query or a failing `systemctl` end the script with status 1 once it has started the units of all other pools. It never trims or scrubs a pool itself. The timers catch up a run missed while the computer was off (`Persistent=true`), the services run on AC power only and after `zfs.target`, a run that hangs in a zpool query ends as failed after `TimeoutStartSec=` instead of keeping the service activating, well before the timer fires again, the two settings ship and enable them, no setting enables a unit of zfs-utils for a single pool, which would trim `ditana-root` twice a week, and the trim stays off by default in a virtual machine.
   - `/usr/lib/ditana/notify-desktop TITLE TEXT`, which shows a notification to every user logged in at a desktop for programs that run as root, such as the Timeshift hooks for `/boot`, runs with stand-ins for `loginctl`, `getent`, `systemd-run`, `timeout` and `notify-send` on a `PATH` that holds nothing else but `bash`. A user is at a desktop where logind holds a session of that user of a graphical type (wayland, x11 or mir), of the class user, and not closing: the greeter, also a graphical one, the session of the user's service manager, a login over ssh and a session whose user has logged out get nothing. Each user at a desktop gets the notification once, however many such sessions the user holds, from `notify-send`, which systemd starts through `systemd-run` as a service of its own, with the user's uid, the primary group from `/etc/passwd` and the supplementary groups, on the session bus at `/run/user/UID/bus`. `notify-send` thus gets nothing of its caller, who runs as root, since the user's other processes may be allowed to trace it, and through its stderr or its controlling terminal would read what root types at a terminal: stdin is `/dev/null`, and stdout and stderr go to the journal, as for every service, so that what `notify-send` says, such as why a notification failed, stands in `journalctl -t notify-send`; it holds no other file descriptor and no controlling terminal, runs in `/`, gets no variable of the caller's environment, not even `PATH`, and a session keyring of its own. The checks run `notify-desktop` as a caller that holds all of those, a terminal as the controlling terminal of its session among them; the stand-in for `systemd-run` starts `notify-send` as systemd starts a service, and refuses every option and property it does not know, such as `--pipe`, `--pty`, `--same-dir` or `--scope`, which would hand something of the caller on. `systemd-run` passes on the title and the text as they stand (`--expand-environment=no`), since systemd would expand `$NAME`, `${NAME}` and `$$` in them otherwise. It waits for the service (`--wait`) and ends with its status, and has systemd unload it afterwards also where it failed (`--collect`): a failed unit would stay, and the system would count as degraded until someone resets it. The notification is critical and does not expire (`--expire-time=0`), so that it is still on screen when the user looks: COSMIC hides one that does not ask so after a few seconds, critical or not. The title and the text follow `--`, so that a text beginning with a dash is not taken for an option. mako and xfce4-notifyd read the text as Pango markup, so `&`, `<` and `>` in it reach `notify-send` as `&amp;`, `&lt;` and `&gt;`, while the title, plain text to every notification daemon, stays as it is; COSMIC's notification daemon 1.12 shows such an entity as it is written. Where nobody is at a desktop, or logind cannot be reached, it does nothing and ends with 0. `notify-desktop` takes 10 seconds at most altogether: every call of `loginctl`, `getent` and `systemd-run` runs under `timeout` with what is left of them, and the service of `notify-send` may run for what is left as well (`RuntimeMaxSec=`), after which systemd kills `notify-send` with SIGKILL (`KillSignal=SIGKILL`), so that a session bus that does not answer holds up the caller no longer than that, however many users are at a desktop, and neither does another process of the user that holds `notify-send` stopped under ptrace, which keeps SIGTERM from it until it lets go; the stand-ins for `timeout` and `systemd-run` shorten a call and a service to 2 seconds, and the check of a session bus that does not answer and of a `notify-send` that takes no notice of SIGTERM shows that each call and each service ends within the 10 seconds after the start. Where the notification does not reach a user, because `notify-send` fails, the user has no entry in `/etc/passwd`, or the session bus does not answer in time or another process of the user holds `notify-send` until then, it still notifies the others, names each user it did not reach on stderr and ends with 1; called with anything but a title and a text, it ends with 2.
   - Every file a setting puts into `/etc/timeshift/backup-hooks.d/` or `/etc/timeshift/restore-hooks.d/` lies right in that directory, is executable, and has a name of letters, digits, underscores and hyphens only. Timeshift runs its hooks through `run-parts`, which passes over any other file without a word, such as a `ditana-boot.sh`, and nothing would show it until a restore across a kernel update leaves a system that does not start. `configure-automatic-snapshots-btrfs-boot` ships both `ditana-boot` hooks and every program under `/usr/lib/ditana/` that they name, `notify-desktop` among them, by default exactly where Timeshift runs in btrfs mode, with `configure-automatic-snapshots` and `btrfs-filesystem`: on ext4 and xfs Timeshift copies `/boot` along with the rest, and on ZFS `zfs-autosnap` takes the snapshots instead.
   - The two `ditana-boot` hooks carry `/boot`, a partition of its own, through the btrfs snapshots of Timeshift, which hold the subvolume `@` alone. They run as Timeshift runs them, with `TS_SNAPSHOT_PATH` naming the snapshot, against a system in a temporary directory, with stand-ins for `btrfs`, `mountpoint` and `systemd-cat` and the real `rsync` on a `PATH` that holds nothing else but the programs they call, and with a stand-in for `notify-desktop` in that system. After a snapshot, the backup hook copies `/boot` into it beside `@`, every file with its content and mode, but nothing of the EFI system partition at `/boot/efi`; a copy that `rsync` cannot complete, as on a full disk, leaves nothing behind in the snapshot, and the hook ends with status 1. After a restore, the restore hook writes `/boot` back as it was when the snapshot was taken, without a kernel that came only later, and also where a file has changed but kept its size and its time of modification; the EFI system partition stays as it is. Before that, it copies `/boot` into the snapshot that Timeshift takes before each restore, "Before restoring ...", for which Timeshift runs no backup hooks. Timeshift takes that snapshot only once until the next reboot and reuses it for every further restore: a copy it holds already stays, since `/boot` holds what the earlier restore wrote by then, and where the restore is undone before the reboot, by restoring "Before restoring ..." itself, `/boot` comes back from that copy. Where the copy into "Before restoring ..." fails, the hook leaves `/boot` as it is, ends with status 1 and names the snapshot to restore once more: doing so before the reboot, once there is room, makes the copy and writes `/boot` back, and undoing the restore instead leaves `/boot` as it is, which still belongs to that snapshot then, with a line saying so and nothing else. `/boot` also stays as it is where the snapshot holds no copy, as one taken before the hooks were installed, where Timeshift restored another system than the running one, and, with status 1, where Timeshift did not put the restored `@` in place; each time the hook says so. It ends with status 1 as well where it cannot write `/boot` back. Timeshift shows the output of its hooks in a terminal at most and writes it to no log, so that whoever takes or restores a snapshot from Timeshift's window would see none of it and learn of a `/boot` that does not fit the restored system only in emergency mode after the reboot. Where the backup hook cannot copy `/boot`, where the restore hook leaves `/boot` as it is although Timeshift restored the system that runs, because the copy into "Before restoring ..." failed or the snapshot holds no copy, and where it cannot write `/boot` back, the hook writes its line to the journal as well, as `ditana-boot` (`journalctl -t ditana-boot`) with the priority err, or warning for a snapshot without a copy, and shows a notification titled `Timeshift: /boot` through `notify-desktop`. The notification has a text of its own, which begins with what to do and points to `journalctl -t ditana-boot` for the line: mako, the notification daemon of niri and Wayfire, shows the title and three lines of 35 characters of a notification by default, in 10-point JetBrainsMono Nerd Font Mono in a box of 300 by 100 pixels, and the line would not fit. The check reckons the lines as mako would wrap them, breaking a line in fewer places than Pango does. After a snapshot the notification says to make room on the disk and take a new snapshot, since Timeshift reports right after it that the snapshot is saved; after a restore whose copy into "Before restoring ..." failed, to make room on the disk and redo the restore before restarting; and after a restore that may leave a system that does not start, to use the Ditana rescue system should it not start. A restore shows one notification at most: the backup hook, which the restore hook runs for "Before restoring ...", shows none where its copy fails, and the restore hook shows its own. A snapshot or a restore that goes as it should shows none and writes nothing to the journal, and so does a restore of another system, one where Timeshift did not put the restored `@` in place, and one that undoes a restore whose copy into "Before restoring ..." failed. In the rescue system of the installation medium, which has no journal, the line stands in the terminal alone, without the line that `systemd-cat` adds there after each, saying that it found no journal; the stand-in for `systemd-cat` fails as it does there in the check of that case. The stand-in for `notify-desktop` fails every time, which shows that the status of a hook does not depend on the notification. Neither hook does anything for a snapshot in rsync mode, nor where `/boot` is no mount point of its own. The checks of the two hooks skip where `rsync` is missing; the workflows install it.

Run them all locally:

```bash
pre-commit run --all-files
```

Install pre-commit if you don't have it:

```bash
pacman -Syu pre-commit
```

The CI runs the identical hooks within an `archlinux:base-devel` container, where a skip constitutes an error unless the workflow expects it (see below).

### Checks that cannot run everywhere

Some checks require something that is not present on every machine. When it is missing, the check skips, emitting a line starting with ℹ️ that identifies the skip, while the remaining checks proceed. `pre-commit` displays the lines from `validate-logic.py` solely when using `--verbose` or if the hook fails; the line from the kdlfmt hook always appears, as that hook is `verbose`. Each skip is processed via `skip()` in `validate-logic.py`, and a check fails if any other code in that script prints ℹ️. The kdlfmt hook also skips via `skip()`, by calling `validate-logic.py --skip NAME MESSAGE`, which treats any other arguments as a usage error:

| Skip | Missing | Not checked |
| --- | --- | --- |
| `kdlfmt` | `kdlfmt` | the KDL syntax |
| `dialog-tmux` | `dialog` or `tmux` | whether the box that a step shows where an input breaks its `extra-validation` shows the whole expression |
| `raku` | `raku`, which Ditana installs as `rakudo-bin` from its own repository | which names the rule for computer names in `host-name` accepts and refuses |
| `niri` | `niri` | whether niri takes its configuration from the skeleton |
| `jeepney-dbus-daemon` | `python-jeepney` or `dbus-daemon` | how `row-order.py` watches the keyboard through niri’s accessibility interface |
| `user-manager` | a systemd user manager | `launch` within a transient scope |
| `block-device` | a block device node in `/dev` | `open-disks` on a block device |
| `german-locale` | a German locale | `waybar-io-pressure` when operating under a German locale |
| `systemd-tmpfiles` | `systemd-tmpfiles` | the content generated by the RAM disk rules for an account with a home directory of `/` and for a user created from the skeleton |
| `other-account` | a uid different from 0 capable of owning a symbolic link, where the checks run as root | the RAM disk checks below a symbolic link that is not owned by root |
| `pacman-conf` | `pacman-conf` | whether pacman reads back what `no-extract` enters |
| `pacman-fakeroot` | `pacman` or `fakeroot` | the private copy of the file lists, and the NoExtract patterns, the dependencies those patterns rely on, the user units of the portals, of nautilus, and of the notification daemons, the package `niri_window_buttons`, and the packages behind Wayfire’s plugins, applied to the repositories |
| `ditana-mirrorlist` | `/etc/pacman.d/ditana-mirrorlist` | the NoExtract patterns applied to the Ditana repository, whether `niri_window_buttons` installs the module where `niri.jsonc` looks for it, and whether a package of `install-wayfire` installs each plugin that `wayfire.ini` loads |
| `file-lists` | usable file lists: no network, a failing mirror, a timeout, a response that pacman cannot read, or a cache directory that cannot be written to | the NoExtract patterns, the dependencies those patterns depend on, the user units of the portals, of nautilus, and of the notification daemons, the package `niri_window_buttons`, and the packages behind Wayfire’s plugins, applied to the repositories |
| `portal-packages` | `dbus-run-session`, one of the portal packages `xdg-desktop-portal`, `xdg-desktop-portal-gnome`, `xdg-desktop-portal-gtk`, `xdg-desktop-portal-cosmic`, `xdg-desktop-portal-wlr`, or `gnome-keyring`, or the `*-portals.conf` of niri (`niri` or `niri-git`), XFCE (`xfce4-session`), or Wayfire (`wayfire`) | where xdg-desktop-portal routes each interface under niri, COSMIC, XFCE, and Wayfire |
| `visudo` | `visudo`, which comes with `sudo` | the syntax of the files that settings ship into `/etc/sudoers.d/` |
| `rsync` | `rsync`, which comes with `timeshift` | the Timeshift hooks that copy `/boot` into each btrfs snapshot and write it back at its restore |

In CI, a skip constitutes an error unless the environment variable `DITANA_EXPECTED_SKIPS` names it in its blank-separated list. A missing prerequisite or absent network then fails the run rather than allowing it to pass with fewer checks, ensuring CI coverage does not diminish without notice. Conversely, a name listed whose corresponding check does not skip is also an error, as such a stale entry could allow the skip to pass unnoticed upon recurrence; `kdlfmt` is exempt, since its own hook decides whether it skips. `validate-logic.py` treats a run as CI when `CI` is set, as GitHub Actions sets it to `true`, unless it is empty, `false`, or `0`, regardless of case or surrounding whitespace. The workflows expect `user-manager`, `german-locale` and `raku`, as their container lacks a systemd user session, a German locale and `raku`, which neither core nor extra holds: Ditana installs `rakudo-bin` from its own repository. They run `pre-commit` with `--verbose` so that each log shows which checks were skipped and confirms the list expects them. To run the checks locally with the same strictness as CI, include in `DITANA_EXPECTED_SKIPS` the skips this machine cannot avoid, if any:

```bash
CI=true DITANA_EXPECTED_SKIPS="" pre-commit run --all-files --verbose
```

## How to contribute

1. **Find the relevant file.** Compositor-specific tweaks go in `settings/dialogs/desktop-environment/<de>.kdl`. Hardware support in `advanced/hardware-support.kdl`. New dev-tool packages in `advanced/development-tools.kdl`. And so on. The directory layout mirrors the dialog hierarchy.
2. **Add a setting** following the *Anatomy of a setting* template. Don't expose every internal toggle as a dialog — internal settings (no `dialog-name`) are perfectly fine and usually preferred for derived behaviour.
3. **Comment the *why*, not the *what*.** Anyone can see what `chroot-script` does; explain why the setting exists, what edge case prompted it, what alternative was rejected.
4. **Keep package lists in `arch-packages` alphabetical** when there's no logical grouping, and use comment-grouped lists otherwise (see `xfce.kdl` for the pattern).
5. **Run `pre-commit run --all-files`** before pushing.
6. **Open a PR** with a description of the user-visible effect and any compatibility concern.

You don't need to understand the whole installer to contribute meaningfully. If you know a hardware quirk, a compositor caveat, or a sensible default for a class of users — that knowledge fits cleanly into a single setting in a single file.

### Example: adding a GPU compatibility note

In `settings/dialogs/advanced/hardware-support.kdl`:

```kdl
- name="some-gpu-workaround" \
  available="`some-gpu-detected`" \
  default-value=#true {
    chroot-script "echo 'options foo bar=1' >> /etc/modprobe.d/foo.conf"
}
```

That's a complete contribution. No installer changes needed.

## Format

This repository uses [KDL v2](https://kdl.dev) — a document language with native comments, raw strings, and a clean tree shape. Both the schema (`ditana-schema.json`) and the converter (`json-kdl-converter`) are versioned with the configuration so that any commit is reproducibly buildable.

## Integration

On every push to `main`, a GitHub Action runs the hooks inside an `archlinux:base-devel` container, packages the configuration into `ditana-config.tar.gz`, and uploads it to the `latest` release. The Ditana installer downloads this archive both at ISO build time and at installation time (with the ISO-bundled version as fallback). This means an improvement merged here ships to users on their next install, without re-spinning an ISO.

The `develop` branch ships to the corresponding `develop-latest` release tag, which is what the Ditana development ISO consumes.

A third workflow runs the identical hooks within the same container on `main` once daily and publishes nothing, ensuring that a change in the Arch or Ditana repositories which disrupts a NoExtract pattern, or changes where xdg-desktop-portal routes an interface, becomes evident without requiring a commit. It may also be started by hand. GitHub disables a scheduled workflow in a public repository after 60 days of inactivity within the repository. Its alerts are sent to the person who created the workflow; after a change to the `cron` line, to the author of that change; and after the workflow has been disabled and re-enabled – such as after those 60 days – to the person who enabled it.

Since the checks compare the NoExtract patterns against the current repositories, a mirror that is offline or a missing network also fails the two release workflows; `latest` or `develop-latest` is then updated through a re-run or the next push. The workflows write `/etc/pacman.d/ditana-mirrorlist` directly, using the two servers from the package `ditana-mirrorlist`; when the Ditana mirrors change, the workflows must be updated accordingly. A container lacks a block device under `/dev`, so they create the node `/dev/ditana-validate-block`, enabling the block-device case of `open-disks` to execute.

# cuore-iso

The bootable installer for Cuore, an Arch Linux desktop where every app is your choice.
It boots a live Arch system, asks a few questions (the configurator), installs Arch
Linux and Cuore's system packages from a package mirror carried on the ISO itself,
creates the user, and runs Cuore's setup for them.

> Cuore is in early development: release candidates, not yet a stable release.

Packages come only from Arch Linux's official repositories and Cuore's own signed
repository. The install works offline.

## Building the ISO

The ISO is built inside a container (rootless podman); nothing runs as root on the host.

    make iso                                     # same as:
    bin/cuore-iso-make --no-boot-offer

    make iso CHANNEL=rc                          # the rc channel's published packages
    make iso REPO=../cuore-pkgs/out              # a local copy instead; never a release ISO

Output goes into `release/`, about 4 GB; the first build downloads the packages into
`~/.cache/cuore/` and later builds reuse them. Rootless podman can't create a device
filesystem, so the throwaway build container bind-mounts its own `/dev` where Arch's
`pacstrap` would mount one (cuore's D110). `--repo` uses a local copy of Cuore's signed package
repository, as `cuore-pkgs/bin/build` writes it; without it the published repository
is used, which is the default. The build ends by saying which Cuore package it used,
where that came from and which keys it trusted. `--rc` and `--edge` pick those channels; `--debug` adds build details to the
live system.

## Autoinstall

The ISO installs itself with no keyboard when it finds its configuration on a second
drive labelled `cidata` (the cloud-init `NoCloud` label, which QEMU, libvirt, Proxmox
and Packer can all attach). With no such drive, the configurator runs as usual.

| File | Required | Purpose |
|------|----------|---------|
| `user_configuration.json` | Yes | archinstall config: disk, hostname, timezone, keyboard |
| `user_credentials.json` | Yes | Username and password hash |
| `user_full_name.txt` | No | Git full name |
| `user_email_address.txt` | No | Git email |
| `user_encrypt_installation.txt` | No | `true` when `user_configuration.json` has a `disk_encryption` block |
| `authorized_keys` | No | SSH public keys, one per line |

These are the configurator's own output files: run one interactive install and copy
what it wrote into `/root`. Generate the password hash with `openssl passwd -6`.
Encryption is set by the `disk_encryption` block in `user_configuration.json`, which
holds the passphrase in plain text, so treat such a drive with care.

When `authorized_keys` is present, the install puts it in the user's
`~/.ssh/authorized_keys`, enables `sshd`, and opens port 22 in the firewall. A normal
install leaves SSH off.

    mkdir cidata
    cp user_configuration.json user_credentials.json authorized_keys cidata/
    genisoimage -output cidata.iso -volid cidata -joliet -rock cidata/

Encrypted installs still ask for the disk password at the first boot.

## Testing

- `make lint`, `make test` (our tests and the unit tests under `test/unit/`, in an
  Arch container without network) and `make security`.
- `bin/cuore-iso-boot release/<name>.iso` boots an ISO in a QEMU window, with a fresh
  disk, to try the installer yourself (Ctrl+Alt+F for full screen).
- `bin/cuore-iso-test` drives a full install in a headless VM, reading the screen
  with OCR, and `test/integration` runs scenarios against an unattended install.
  Both need QEMU, OVMF, socat, ImageMagick and Tesseract on the host, and say so if
  they're missing.

## Licence

GPL-3.0. The ISO builder started from another project's, under the MIT licence; its
notice is in [NOTICE](NOTICE).

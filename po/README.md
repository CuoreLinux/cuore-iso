# Translations

The installer's screens can be translated (cuore DECISIONS.md D153). They are in
English today; every message is in `cuore-installer.pot`, made by `tools/po-update`.
The questions the installer shares with Cuore (keyboard, account, computer name,
terminal, theme, sizes) and the chooser are in Cuore's own template, in the `cuore`
repository.

Start a translation with `msginit -i po/cuore-installer.pot -o po/<language>.po`.
The ISO build compiles every `.po` here into the live system.

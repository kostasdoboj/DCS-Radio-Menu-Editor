# DCS-Radio-Menu-Builder

Build F10 radio menus for your DCS missions without writing a line of Lua.

DCS Radio Menu Builder is a desktop app for DCS World mission makers. You design your F10 "Other" radio menus in an editor, see how they'll look to pilots, and the app generates clean, ready-to-paste Lua. It suits quick training missions, full squadron ops and anything in between.


<p align="center">
  <a href="https://modhangar.com/mods/dcs-radio-menu-builder/"><img src="https://modhangar.com/insignia/modhangar-en.png" alt="DCS Radio Menu Builder on Modhangar" /></a>
</p>

**Features**

**Visual menu editor**

Create menus, submenus and commands in a few clicks
Nest submenus as deep as you need
Reorder anything, and mix commands and submenus in any order
Right-click any menu to add a command or submenu directly inside it
Each item shows the F-key it will have in the game

**Flexible commands**

Set a flag: trigger Mission Editor actions such as spawning tankers, enemies or targets
Custom Lua: run your own script for messages, smoke, spawns or anything else DCS scripting can do

**Choose who sees each menu**

Blue coalition only
Red coalition only
Everyone
A single group, such as a tasking menu just for "Viper 1"

**In-game preview**

Click through the menu exactly as a pilot would under F10 Other
Use F1–F12 to navigate, just like in the cockpit
Switch between Blue, Red and group views to check who sees what
See what each command will do before you fly

**Clean, safe Lua output**

Lua is generated live as you build, with color highlighting
Copy it to the clipboard or export it as a .lua file
Invalid menu names are caught, with a suggested fix
Quotes and special characters in names are handled automatically
Non-English names (Greek included) export correctly
Warnings when a menu has more entries than DCS has F-keys

**Built for real work**

Save and reopen projects, with a reminder about unsaved changes
Older v2.0 projects open automatically
Light and dark mode
Keyboard shortcuts for common actions
Remembers your window size, layout and theme

**Who it's for**

Mission makers who want working radio menus fast
Virtual squadrons running training, ops and events
Server admins who want interactive missions without deep scripting

**How it works**

Build your menus and commands in the editor
Preview them as Blue, Red or a specific group
Export the Lua and load it in your mission with a DO SCRIPT or DO SCRIPT FILE trigger

**Need help?** https://discord.gg/e9fzMe9erA

<img width="1422" height="1292" alt="image" src="https://github.com/user-attachments/assets/3cb5d83d-2f1b-42a8-bc6b-d5f3c599c74e" />

<img width="1427" height="1295" alt="image" src="https://github.com/user-attachments/assets/cdf5ae32-611b-4bec-8625-3d2629ac6109" />


## Build it yourself

You need Python 3 on Windows, with `DCS_Radio_Menu_Builder_3.py` and `logo.png` in the same folder:

```
pip install PyQt5==5.15.11 PyQt5-sip==12.17.0 pyinstaller
pyinstaller --onefile --windowed --add-data "logo.png;." DCS_Radio_Menu_Builder_3.py
```

The exe appears in the `dist` folder. The releases are built with [auto-py-to-exe](https://pypi.org/project/auto-py-to-exe/), which runs PyInstaller for you.

## Contributing

Bug reports and ideas are welcome in [Issues](../../issues). See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Copyright (C) 2024-2026 kostasdoboj (=GR= Jackal)

DCS Radio Menu Builder is free software under the [GNU General Public License v3.0](LICENSE). It comes with no warranty.

The Lua you export is yours to use in any mission. The app's license places no conditions on it.

The exe also contains PyQt5, Qt, Python and other software, each under its own license. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

This project is not affiliated with or endorsed by Eagle Dynamics. DCS World is a trademark of Eagle Dynamics SA.

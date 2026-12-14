# Bundled BepInEx Runtime

The product bundles the official BepInEx Windows x64 release for Unity Mono:

- Version: `5.4.23.2`
- Asset: `BepInEx_win_x64_5.4.23.2.zip`
- Package SHA256:
  `f752ce4e838f4c305b9da1404b6745f2cff23b8bfd494f79f0c84d0a01f59b46`
- Source:
  <https://github.com/BepInEx/BepInEx/releases/tag/v5.4.23.2>

Included license files:

- `LICENSE`: BepInEx, MIT
- `UNITYDOORSTOP-LICENSE`: UnityDoorstop, LGPL-2.1

`desktop/bepinex_install.py` verifies the ZIP SHA256 before installing any
files. Product builds must fail if the package or licenses are missing or
modified unexpectedly.

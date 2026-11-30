# GNOME Quick Settings integration

MediaGrab ships an optional GNOME Shell extension that adds a **MediaGrab** item to Quick Settings. It shows live queue counts (`N active · N done · N failed`) from MediaGrab's session D-Bus API and launches the app when clicked. The extension degrades gracefully when MediaGrab is not running.

## Install

```sh
python scripts/install_gnome_extension.py
```

Then log out and back in (on X11, restarting GNOME Shell also works). Enable it with `gnome-extensions enable mediagrab@github.com` if the installer could not.

## Remove

```sh
gnome-extensions disable mediagrab@github.com
rm -rf ~/.local/share/gnome-shell/extensions/mediagrab@github.com
```

The extension only calls the local `Status` D-Bus method and launches `mediagrab`; it does not read URLs or transfer data off the machine.

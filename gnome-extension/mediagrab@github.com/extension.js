/* GNOME Quick Settings status item for MediaGrab. */
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as QuickSettings from 'resource:///org/gnome/shell/ui/quickSettings.js';

import {Extension, gettext as _} from 'resource:///org/gnome/shell/extensions/extension.js';

const BUS_NAME = 'io.github.SakibShahariar.MediaGrab';
const OBJECT_PATH = '/io/github/SakibShahariar/MediaGrab';
const INTERFACE_NAME = 'io.github.SakibShahariar.MediaGrab1';

export default class MediaGrabExtension extends Extension {
    enable() {
        this._proxy = new Gio.DBusProxy({
            g_connection: Gio.DBus.session,
            g_name: BUS_NAME,
            g_object_path: OBJECT_PATH,
            g_interface_name: INTERFACE_NAME,
            g_flags: Gio.DBusProxyFlags.NONE,
        });
        this._proxy.init_async(GLib.PRIORITY_DEFAULT, null, (proxy, result) => {
            try {
                proxy.init_finish(result);
            } catch (error) {
                log(`MediaGrab Quick Settings: D-Bus unavailable: ${error.message}`);
            }
        });

        this._toggle = new QuickSettings.QuickMenuToggle({
            title: _('MediaGrab'),
            subtitle: _('Idle'),
            icon_name: 'folder-download-symbolic',
        });
        this._toggle.connect('clicked', () => this._launchApp());
        this._addToQuickSettings();
        this._refresh();
        this._timeoutId = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 3, () => {
            this._refresh();
            return true;
        });
    }

    disable() {
        if (this._timeoutId) {
            GLib.source_remove(this._timeoutId);
            this._timeoutId = 0;
        }
        if (this._toggle) {
            const menu = Main.panel.statusArea.quickSettings?.menu;
            try {
                if (menu && typeof menu.removeChild === 'function')
                    menu.removeChild(this._toggle);
                else if (menu?._grid)
                    menu._grid.remove_child(this._toggle);
            } catch (error) {
                log(`MediaGrab Quick Settings: remove failed: ${error.message}`);
            }
            this._toggle.destroy();
            this._toggle = null;
        }
        this._proxy = null;
    }

    _addToQuickSettings() {
        const menu = Main.panel.statusArea.quickSettings?.menu;
        if (menu && typeof menu.addChild === 'function') {
            menu.addChild(this._toggle);
            return;
        }
        if (menu?._grid) {
            menu._grid.add_child(this._toggle);
            return;
        }
        log('MediaGrab Quick Settings: no available menu grid');
    }

    _refresh() {
        if (!this._proxy || !this._toggle || !this._proxy.g_name_owner)
            return;
        this._proxy.call(
            'Status', null, Gio.DBusCallFlags.NONE, 3000, null,
            (proxy, result) => {
                try {
                    const [json] = proxy.call_finish(result).deepUnpack();
                    const counts = JSON.parse(json);
                    const active = counts.active ?? 0;
                    const completed = counts.completed ?? 0;
                    const failed = counts.failed ?? 0;
                    const parts = [];
                    if (active) parts.push(`${active} active`);
                    if (completed) parts.push(`${completed} done`);
                    if (failed) parts.push(`${failed} failed`);
                    if (this._toggle)
                        this._toggle.subtitle = parts.length ? parts.join(' · ') : _('Idle');
                } catch (error) {
                    log(`MediaGrab Quick Settings: status failed: ${error.message}`);
                }
            }
        );
    }

    _launchApp() {
        const context = global.get_context();
        context.get_app_launch_context().spawn_async(
            ['mediagrab'], null, Gio.AppLaunchFlags.DEFAULT
        );
    }
}

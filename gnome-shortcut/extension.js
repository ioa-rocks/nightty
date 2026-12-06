// SPDX-License-Identifier: MPL-2.0

import Gio from 'gi://Gio';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const APP_ID = 'pw.blackbird.SurfaceWorkspace';
const KEYBINDING = 'toggle-nightty';
const MEDIA_KEYS = 'org.gnome.settings-daemon.plugins.media-keys';
const LEGACY_BINDING = '/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/surface-workspace/';

export default class NighttyShortcut extends Extension {
    enable() {
        this._settings = this.getSettings();
        const action = Main.wm.addKeybinding(KEYBINDING, this._settings,
            Meta.KeyBindingFlags.IGNORE_AUTOREPEAT, Shell.ActionMode.NORMAL | Shell.ActionMode.OVERVIEW,
            () => this._toggle());
        if (action === Meta.KeyBindingAction.NONE)
            throw new Error('Could not register the Nightty shortcut');

        // Keep the old shortcut available until the Shell loads this extension.
        const mediaKeys = new Gio.Settings({schema_id: MEDIA_KEYS});
        const bindings = mediaKeys.get_strv('custom-keybindings');
        if (bindings.includes(LEGACY_BINDING))
            mediaKeys.set_strv('custom-keybindings', bindings.filter(binding => binding !== LEGACY_BINDING));
    }

    disable() {
        Main.wm.removeKeybinding(KEYBINDING);
        this._settings = null;
    }

    _toggle() {
        const app = Shell.AppSystem.get_default().lookup_app(`${APP_ID}.desktop`);
        if (!app)
            return;

        const [window] = app.get_windows();
        if (window && (Main.overview.visible || !window.has_focus())) {
            Main.activateWindow(window);
            return;
        }

        // Nightty owns its hidden window. Give it the shortcut's activation
        // token when it needs to map that window again.
        Main.overview.hide();
        const context = window ? null : global.create_app_launch_context(0, -1);
        app.get_app_info().launch([], context);
    }
}

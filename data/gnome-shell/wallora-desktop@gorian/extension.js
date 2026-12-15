import Cairo from 'gi://cairo';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const TITLE = 'wallora-desktop-wallpaper';

function isWallora(win) {
    if (!win)
        return false;
    try {
        return win.get_title() === TITLE;
    } catch (e) {
        return false;
    }
}

function pin(win) {
    try {
        win.set_type(Meta.WindowType.DESKTOP);
    } catch (e) {}
    try {
        win.lower();
    } catch (e) {}
    try {
        win.stick();
    } catch (e) {}
    try {
        win.set_input_region(new Cairo.Region());
    } catch (e) {}
}

function pinAll() {
    let found = 0;
    for (const actor of global.get_window_actors()) {
        const win = actor.meta_window;
        if (!isWallora(win))
            continue;
        pin(win);
        found += 1;
    }
    return found;
}

export default class WalloraDesktopExtension extends Extension {
    enable() {
        this._source = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 400, () => {
            pinAll();
            return GLib.SOURCE_CONTINUE;
        });
        pinAll();
    }

    disable() {
        if (this._source) {
            GLib.source_remove(this._source);
            this._source = 0;
        }
    }
}

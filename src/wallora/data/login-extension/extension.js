// Static GDM background for GNOME Shell 51.
// The greeter does not read picture-uri. #lockDialogGroup is painted
// as a flat color by the theme, and an inline background-image on that
// same widget never showed. A child under the login dialog carries the
// picture, and gdm.css forces the group itself transparent.

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const IMAGE_PATH = '/usr/local/share/wallora/login-background.jpg';

export default class WalloraLoginExtension extends Extension {
    enable() {
        this._actor = null;
        this._monitor = null;
        this._reloadId = 0;
        this._monitorsId = 0;
        this._misses = 0;
        try {
            if (!Main.sessionMode.isGreeter) {
                log('[wallora-login] nie greeter, pomijam');
                return;
            }
            this._watch();
            this._monitorsId = Main.layoutManager.connect(
                'monitors-changed', () => this._apply());
            this._apply();
        } catch (error) {
            logError(error, '[wallora-login]');
            this._clearActor();
        }
    }

    disable() {
        if (this._reloadId) {
            GLib.source_remove(this._reloadId);
            this._reloadId = 0;
        }
        if (this._monitorsId) {
            Main.layoutManager.disconnect(this._monitorsId);
            this._monitorsId = 0;
        }
        if (this._monitor) {
            this._monitor.cancel();
            this._monitor = null;
        }
        this._clearActor();
    }

    _dialogGroup() {
        return Main.screenShield?._lockDialogGroup ?? null;
    }

    _watch() {
        const file = Gio.File.new_for_path(IMAGE_PATH);
        try {
            this._monitor = file.monitor(Gio.FileMonitorFlags.WATCH_MOVES, null);
            this._monitor.connect('changed', () => this._scheduleApply());
        } catch (error) {
            logError(error, '[wallora-login] monitor');
        }
    }

    _scheduleApply() {
        if (this._reloadId)
            return;
        this._reloadId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 200, () => {
            this._reloadId = 0;
            this._apply();
            return GLib.SOURCE_REMOVE;
        });
    }

    _clearActor() {
        if (this._actor) {
            this._actor.destroy();
            this._actor = null;
        }
    }

    _ensureActor(group) {
        if (this._actor && this._actor.get_parent() === group)
            return this._actor;
        this._clearActor();
        this._actor = new St.Widget({
            name: 'wallora-login-background',
            reactive: false,
            style_class: 'wallora-login-bg',
        });
        group.insert_child_at_index(this._actor, 0);
        group.set_child_below_sibling(this._actor, null);
        return this._actor;
    }

    _cover(actor) {
        const monitor = Main.layoutManager.primaryMonitor;
        if (!monitor)
            return;
        actor.set_position(0, 0);
        actor.set_size(monitor.width, monitor.height);
    }

    _apply() {
        const group = this._dialogGroup();
        if (!group) {
            this._misses += 1;
            if (this._misses < 40)
                this._scheduleApply();
            else
                log('[wallora-login] brak lockDialogGroup');
            return;
        }
        this._misses = 0;
        const file = Gio.File.new_for_path(IMAGE_PATH);
        if (!file.query_exists(null)) {
            this._clearActor();
            log('[wallora-login] brak pliku');
            return;
        }
        const uri = file.get_uri();
        const actor = this._ensureActor(group);
        this._cover(actor);
        actor.style =
            'background-repeat: no-repeat;' +
            'background-position: center;' +
            'background-size: cover;' +
            `background-image: url("${uri}");`;
        log(`[wallora-login] ${uri}`);
    }
}

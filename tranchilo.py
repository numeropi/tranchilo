#!/usr/bin/python3
#    Tranchilo (fork of cropgui), a graphical front-end for lossless jpeg cropping
#    Copyright (C) 2009 Jeff Epler <jepler@unpythonic.net>
#    This program is free software; you can redistribute it and/or modify
#    it under the terms of the GNU General Public License as published by
#    the Free Software Foundation; either version 2 of the License, or
#    (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU General Public License for more details.
#
#    You should have received a copy of the GNU General Public License
#    along with this program; if not, write to the Free Software
#    Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA  02111-1307  USA

from cropgui_common import *
from cropgui_common import _

import gi
#from gi.repository import GObject as gobject
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk as gtk
from gi.repository import GLib
from gi.repository import Gdk as gdk
from gi.repository import GdkPixbuf as GdkPixbuf
from gi.repository import Gio
from gi.repository import Pango
import filechooser

import argparse
import cairo
import datetime
import math
import signal
import subprocess
import sys
import threading
import time
import traceback
import webbrowser

APP_NAME = "Tranchilo"
APP_FORGE_URL = "https://codeberg.org/kapis/tranchilo"
APP_LOGO_NAME = "tranchilo.png"
APP_AUTHORS = [
    "Jeff Epler (jepler@unpythonic.net)",
]
APP_CONTRIBUTORS = [
    "Kapis (kapis@riseup.net)",
    "Onno Garms",
    "Conrad Hughes",
    "Reuben Peterkin",
    "Rafael Schouten",
    "Piotr Beling",
    "Jakub Wilk",
    "Jing Wang",
    "and others — see git history",
]

def app_logo_path():
    """Resolve Tranchilo logo (repo root or installed module dir)."""
    candidates = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), APP_LOGO_NAME),
        os.path.join(os.path.dirname(cropgui_common.__file__), APP_LOGO_NAME),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None

# otherwise, on hardy the user is shown spurious "[application] closed
# unexpectedly" messages but denied the ability to actually "report [the]
# problem"
def excepthook(exc_type, exc_obj, exc_tb):
    if issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
        return
    try:
        w = app['window1']
    except NameError:
        w = None
    lines = traceback.format_exception(exc_type, exc_obj, exc_tb)
    print("".join(lines))
    m = gtk.MessageDialog(
        transient_for=w,
        modal=True,
        destroy_with_parent=True,
        message_type=gtk.MessageType.ERROR,
        buttons=gtk.ButtonsType.OK,
        text=_("Stepconf encountered an error.  The following "
               "information may be useful in troubleshooting:\n\n")
               + "".join(lines),
    )
    m.show()
    m.run()
    m.destroy()
sys.excepthook = excepthook

import cropgui_common
gladefile = os.path.join(os.path.dirname(cropgui_common.__file__),
                "cropgui.glade")

class DragManager(DragManagerBase):
    def __init__(self, g):
        self.g = g
        self.idle = None
        self.busy = False

        DragManagerBase.__init__(self)

        w = g['window1']
        i = g['eventbox1']

        i.connect('button-press-event', self.press)
        i.connect('motion-notify-event', self.motion)
        i.connect('button-release-event', self.release)
        i.connect('leave-notify-event', self.leave)
        w.connect('delete-event', self.close)
        w.connect('key-press-event', self.key)
        g['toolbutton1'].connect('clicked', self.done)
        g['toolbutton2'].connect('clicked', self.escape)
        prev_btn = g['toolbutton_prev']
        if prev_btn is not None:
            prev_btn.connect('clicked', self.previous)
        split_btn = g['toolbutton_split']
        if split_btn is not None:
            split_btn.connect('toggled', self.on_split_toggled)
            self.split_mode = split_btn.get_active()
        g['toolbutton3'].connect('clicked', lambda *a: g.rotate_selected('ccw'))
        g['toolbutton4'].connect('clicked', lambda *a: g.rotate_selected('cw'))
        deskew_btn = g['toolbutton_deskew']
        if deskew_btn is not None:
            deskew_btn.connect('toggled', g.on_deskew_toggled)
        i.connect('scroll-event', self.scroll_zoom)

        self.on_deskew_manual = lambda: g._deskew_set_manual_ui()
        self.on_deskew_angle_changed = lambda a: g._deskew_sync_spin(a)

    def ccw(self, event):
        self.rotate_ccw(record=True)
    def cw(self, event):
        self.rotate_cw(record=True)

    def on_history_changed(self):
        g = self.g
        if getattr(g, 'drag', None) is not self:
            return
        if hasattr(g, 'update_history_menu'):
            g.update_history_menu()
            if hasattr(g, 'update_split_fill_bar'):
                g.update_split_fill_bar()

    def coords(self, event):
        return event.x, event.y

    def press(self, w, event):
        if self.image is None:
            return
        # Double-click on the canvas must do nothing (do not finish crop).
        if event.type == gdk.EventType._2BUTTON_PRESS:
            return
        x, y = self.coords(event)
        if self.picking_fill_color:
            if event.button == 1:
                self.apply_fill_color_at(x, y)
            else:
                self.cancel_fill_color_pick()
            return
        if event.button == 3:
            if self.split_mode and self._hit_split(x, y) is not None:
                self.show_split_context_menu(event, x, y)
            elif self._hit_crop_shape(x, y) is not None:
                self.show_crop_shape_context_menu(event, x, y)
            return
        if event.button != 1:
            return
        self.drag_start(x, y, event.state & gdk.ModifierType.SHIFT_MASK)

    def show_split_context_menu(self, event, x, y):
        menu = gtk.Menu()
        create = gtk.MenuItem.new_with_label("Create vertex point")
        create.connect(
            'activate', lambda *a: self.split_create_vertex_at(x, y))
        menu.append(create)
        reset = gtk.MenuItem.new_with_label("Reset")
        reset.connect('activate', lambda *a: self.split_reset())
        menu.append(reset)
        # Eyedropper only with intermediate vertices and solid-colour fill.
        if (len(self.split_points) > 2
                and self.g.settings.get("split_fill_missing", True)):
            define = gtk.MenuItem.new_with_label("Define fill colour")
            define.connect('activate', lambda *a: self.start_fill_color_pick())
            menu.append(define)
        menu.show_all()
        menu.popup_at_pointer(event)

    def show_crop_shape_context_menu(self, event, x, y):
        menu = gtk.Menu()
        create = gtk.MenuItem.new_with_label("Create vertex point")
        create.connect(
            'activate', lambda *a: self.crop_shape_create_vertex_at(x, y))
        menu.append(create)
        reset = gtk.MenuItem.new_with_label("Reset")
        reset.connect('activate', lambda *a: self.crop_shape_reset())
        menu.append(reset)
        if (self.crop_shape_is_nonrect()
                and self.g.settings.get("split_fill_missing", True)):
            define = gtk.MenuItem.new_with_label("Define fill colour")
            define.connect('activate', lambda *a: self.start_fill_color_pick())
            menu.append(define)
        menu.show_all()
        menu.popup_at_pointer(event)

    def _color_picker_cursor(self):
        display = gdk.Display.get_default()
        if display is not None:
            for name in ("color-picker", "eyedropper", "crosshair"):
                try:
                    cursor = gdk.Cursor.new_from_name(display, name)
                except TypeError:
                    cursor = None
                if cursor is not None:
                    return cursor
        return gdk.Cursor(gdk.CursorType.CROSSHAIR)

    def start_fill_color_pick(self):
        self.picking_fill_color = True
        i = self.g['image1']
        win = i.get_window() if i and hasattr(i, 'get_window') else None
        if win is not None:
            win.set_cursor(self._color_picker_cursor())
        self.g.log(_("Click to set fill colour, Esc for default (Settings)"))

    def cancel_fill_color_pick(self):
        if not self.picking_fill_color:
            return
        self.picking_fill_color = False
        # Discard any eyedropper choice and restore the Settings default.
        self.split_fill_color_override = None
        if hasattr(self.g, '_sync_split_fill_color_button'):
            self.g._sync_split_fill_color_button()
        i = self.g['image1']
        if i:
            pointer = get_pointer(i)
            if pointer is not None:
                self.idle_motion(pointer.x, pointer.y)
        self.g.log(_("Fill colour reset to Settings default"))

    def apply_fill_color_at(self, x, y):
        rgb = self.sample_image_color(x, y)
        if rgb is None:
            return False
        color = format_hex_color(*rgb)
        self.split_fill_color_override = color
        # Persist for the next image and across sessions.
        self.g.settings["split_fill_color"] = color
        save_settings(self.g.settings)
        self.picking_fill_color = False
        self.g.log(_("Fill colour: %s") % color)
        if hasattr(self.g, '_sync_split_fill_color_button'):
            self.g._sync_split_fill_color_button()
        elif hasattr(self.g, 'preview_split_fill_color'):
            self.g.preview_split_fill_color(rgb)
        i = self.g['image1']
        if i:
            pointer = get_pointer(i)
            if pointer is not None:
                self.idle_motion(pointer.x, pointer.y)
        return True

    def motion(self, w, event):
        if self.image is None:
            return
        x, y = self.coords(event)
        if event.state & gdk.ModifierType.BUTTON1_MASK:
            self.drag_continue(x, y)
        else:
            self.idle_motion(x, y)

    idle_cursor = gdk.Cursor(gdk.CursorType.WATCH)
    cursor_map = {
        DRAG_TL: gdk.Cursor(gdk.CursorType.TOP_LEFT_CORNER),
        DRAG_L: gdk.Cursor(gdk.CursorType.LEFT_SIDE),
        DRAG_BL: gdk.Cursor(gdk.CursorType.BOTTOM_LEFT_CORNER),
        DRAG_TR: gdk.Cursor(gdk.CursorType.TOP_RIGHT_CORNER),
        DRAG_R: gdk.Cursor(gdk.CursorType.RIGHT_SIDE),
        DRAG_BR: gdk.Cursor(gdk.CursorType.BOTTOM_RIGHT_CORNER),
        DRAG_T: gdk.Cursor(gdk.CursorType.TOP_SIDE),
        DRAG_B: gdk.Cursor(gdk.CursorType.BOTTOM_SIDE),
        DRAG_C: gdk.Cursor(gdk.CursorType.FLEUR),
        DRAG_SPLIT: gdk.Cursor(gdk.CursorType.SB_H_DOUBLE_ARROW),
        DRAG_DESKEW: gdk.Cursor(gdk.CursorType.HAND1),
        DRAG_CROP_SHAPE: gdk.Cursor(gdk.CursorType.HAND1)}

    SPLIT_LINE_TOOLTIP = (
        "Move it horizontally (← / →), or click to create a vertex.")
    CROP_FRAME_TOOLTIP = (
        "Drag handles to resize/shape the frame (pulling outside expands it); "
        "click an edge for a middle point. Split stays inside the frame.")

    def idle_motion(self, x, y):
        i = self.g['image1']
        box = self.g['eventbox1']
        if not i:
            return
        win = i.get_window() if hasattr(i, 'get_window') else None
        if self.image is None:
            # Clear the busy/watch cursor when no image is shown (e.g. after
            # finishing the last Files item).
            if win is not None:
                win.set_cursor(None)
            return
        if self.picking_fill_color:
            rgb = self.sample_image_color(x, y)
            if rgb is not None and hasattr(self.g, 'preview_split_fill_color'):
                self.g.preview_split_fill_color(rgb)
        hover = self.update_split_hover(x, y)
        shape_hover = self.update_crop_shape_hover(x, y)
        tip_widget = box or i
        if tip_widget is not None:
            if self.picking_fill_color:
                tip_widget.set_tooltip_text(None)
            elif hover and self.split_mode:
                tip_widget.set_tooltip_text(self.SPLIT_LINE_TOOLTIP)
            elif shape_hover:
                tip_widget.set_tooltip_text(self.CROP_FRAME_TOOLTIP)
            else:
                tip_widget.set_tooltip_text(None)
        if self.busy:
            cursor = self.idle_cursor
        elif self.picking_fill_color:
            cursor = self._color_picker_cursor()
        else:
            what = self.classify(x, y)
            cursor = self.cursor_map.get(what, None)
        if win is not None:
            win.set_cursor(cursor)

    def leave(self, w, event):
        need_render = False
        if self.split_hover:
            self.split_hover = False
            need_render = True
        if self.crop_shape_hover:
            self.crop_shape_hover = False
            need_render = True
        if need_render and self.image is not None:
            self.render()
        box = self.g['eventbox1']
        if box is not None:
            box.set_tooltip_text(None)
        return False

    def release(self, w, event):
        if self.image is None:
            return
        x, y = self.coords(event)
        self.drag_end(x, y)
        self.g.update_split_fill_bar()

    def split_create_vertex_at(self, x, y):
        ok = DragManagerBase.split_create_vertex_at(self, x, y)
        self.g.update_split_fill_bar()
        return ok

    def split_reset(self):
        DragManagerBase.split_reset(self)
        self.g.update_split_fill_bar()

    def crop_shape_create_vertex_at(self, x, y):
        ok = DragManagerBase.crop_shape_create_vertex_at(self, x, y)
        self.g.update_split_fill_bar()
        return ok

    def crop_shape_reset(self):
        DragManagerBase.crop_shape_reset(self)
        self.g.update_split_fill_bar()

    def done(self, *args):
        # Apply pending deskew in memory, then continue with crop.
        if getattr(self, 'deskew_mode', False):
            if not self.g.apply_deskew_in_memory():
                return
        self.result = 1
        self.loop.quit()

    def on_split_toggled(self, btn):
        self.split_mode = btn.get_active()
        label = _("Crop&Split") if self.split_mode else _("Crop")
        crop_btn = self.g['toolbutton1']
        if crop_btn is not None:
            crop_btn.set_label(label)
        crop_menu = self.g['menuitem_crop']
        if crop_menu is not None:
            self.g._set_menu_item_label(crop_menu, label)
        if hasattr(self.g, 'update_crop_button_tooltip'):
            self.g.update_crop_button_tooltip()
        if not self.split_mode:
            self.split_hover = False
            box = self.g['eventbox1']
            if box is not None:
                box.set_tooltip_text(None)
        if hasattr(self.g, 'update_split_fill_bar'):
            self.g.update_split_fill_bar()
        if self.image is not None:
            self.render()

    def toggle_split(self, *args):
        btn = self.g['toolbutton_split']
        if btn is not None:
            btn.set_active(not btn.get_active())

    def escape(self, *args):
        self.result = 0
        self.loop.quit()

    def save_and_stay(self, *args):
        if getattr(self, 'deskew_mode', False):
            if not self.g.apply_deskew_in_memory():
                return
        self.result = 2
        self.loop.quit()

    def previous(self, *args):
        self.result = 3
        self.loop.quit()

    def request_open(self, *args):
        self.result = 4
        self.loop.quit()

    def request_open_dir(self, *args):
        self.result = 5
        self.loop.quit()

    def request_open_recent(self, path):
        self.g.pending_recent = path
        self.result = 6
        self.loop.quit()

    def request_jump(self, index):
        """Switch to file at index; same index forces a reload from disk."""
        self.g.pending_jump = index
        self.result = 7
        loop = getattr(self, 'loop', None)
        if loop is not None and loop.is_running():
            loop.quit()

    def close(self, *args):
        self.result = -1
        loop = getattr(self, 'loop', None)
        if loop is not None and loop.is_running():
            loop.quit()

    # Zoom adjusts display size in 2% steps, down to ZOOM_MIN_PERCENT.
    # The image lives in a ScrolledWindow so zooming in adds scrollbars
    # instead of growing the window.
    def zoom(self, in_out):
        if self.image is None or not hasattr(self, 'copy_of_original'):
            return
        pct = int(getattr(self, 'zoom_percent', None)
                  or zoom_percent_from_scale(self.scale))
        if in_out == "in":
            if pct >= ZOOM_MAX_PERCENT:
                return
            new_pct = min(ZOOM_MAX_PERCENT, pct + ZOOM_UI_STEP)
        else:
            if pct <= ZOOM_MIN_PERCENT:
                return
            new_pct = max(ZOOM_MIN_PERCENT, pct - ZOOM_UI_STEP)
        self.set_zoom_percent(new_pct)

    def set_zoom_percent(self, new_pct):
        """Set absolute display zoom percent (supports values above 100)."""
        if self.image is None or not hasattr(self, 'copy_of_original'):
            return
        new_pct = int(new_pct)
        new_pct = max(ZOOM_MIN_PERCENT, min(ZOOM_MAX_PERCENT, new_pct))
        pct = int(getattr(self, 'zoom_percent', None)
                  or zoom_percent_from_scale(self.scale))
        if new_pct == pct:
            self.g.update_zoom_buttons()
            return
        new_scale = scale_from_zoom_percent(new_pct)

        # These values get reset below; save and restore them explicitly.
        t, l, r, b = self.top, self.left, self.right, self.bottom
        saved_split = [list(p) for p in self.split_points]
        saved_split_customized = self.split_customized
        # Keep the user's rotation (not only the EXIF orientation).
        saved_rotation = getattr(self, '_rotation', 1) or 1

        image = self.copy_of_original
        # Must reset .w and .h since those may have been "rotated".
        self.w, self.h = image.size
        thumbnail = make_zoom_thumbnail(image, new_pct)
        self._keep_history_on_set_image = True
        try:
            self.image = thumbnail
            self.rotation = 1
            if saved_rotation in (3, 6, 8):
                while self.rotation != saved_rotation:
                    self.rotate_ccw()
            self.scale = new_scale
            self.zoom_percent = new_pct
            # Avoid remapping split against the temporary full-image crop.
            self.split_customized = False
            self.set_crop(t, l, r, b)
            self.split_points = saved_split
            self.split_customized = saved_split_customized
        finally:
            self._keep_history_on_set_image = False
        self.g.update_zoom_buttons()
        self.render()

    def scroll_zoom(self, w, event):
        if self.image is None:
            return False
        # Ctrl+wheel zooms; plain wheel scrolls the ScrolledWindow.
        if not (event.state & gdk.ModifierType.CONTROL_MASK):
            return False
        direction = event.direction
        if direction == gdk.ScrollDirection.UP:
            self.zoom("in")
        elif direction == gdk.ScrollDirection.DOWN:
            self.zoom("out")
        elif direction == gdk.ScrollDirection.SMOOTH:
            if event.delta_y < 0:
                self.zoom("in")
            elif event.delta_y > 0:
                self.zoom("out")
        return True

    # TODO: should the coords be limited to [min..max] here or in set_crop? 
    def key(self, w, e):
        ctrl = bool(e.state & gdk.ModifierType.CONTROL_MASK)
        shift = bool(e.state & gdk.ModifierType.SHIFT_MASK)
        # Ctrl+A: select all rows in the Files list (batch deskew / rotate).
        if ctrl and e.keyval in (gdk.KEY_a, gdk.KEY_A):
            if hasattr(self.g, 'select_all_files') and self.g.select_all_files():
                return True
        if self.image is None:
            if e.keyval == gdk.KEY_Escape: self.escape()
            elif ctrl and e.keyval in (gdk.KEY_q, gdk.KEY_Q):
                self.close()
            elif e.keyval == gdk.KEY_q or e.string == 'q': self.close()
            elif ctrl and e.keyval in (gdk.KEY_o, gdk.KEY_O):
                self.request_open()
            elif ctrl and e.keyval in (gdk.KEY_d, gdk.KEY_D):
                self.request_open_dir()
            return True
        if e.keyval == gdk.KEY_Escape:
            if self.picking_fill_color:
                self.cancel_fill_color_pick()
                return True
            if getattr(self, 'deskew_mode', False):
                self.g.set_deskew_mode(False)
                return True
            self.escape()
        elif e.keyval == gdk.KEY_Return: self.done()
        elif e.keyval in (gdk.KEY_Left, gdk.KEY_KP_Left):
            if shift:
                self.nudge_crop_edge('left', -0.0025)
            elif self.split_mode:
                self.nudge_split_horizontal(-0.0025)
        elif e.keyval in (gdk.KEY_Right, gdk.KEY_KP_Right):
            if shift:
                self.nudge_crop_edge('left', 0.0025)
            elif self.split_mode:
                self.nudge_split_horizontal(0.0025)
        elif e.keyval in (gdk.KEY_Up, gdk.KEY_KP_Up):
            if shift:
                self.nudge_crop_edge('bottom', -0.0025)
            elif self._nav_can_previous():
                self.previous()
        elif e.keyval in (gdk.KEY_Down, gdk.KEY_KP_Down):
            if shift:
                self.nudge_crop_edge('bottom', 0.0025)
            elif self._nav_can_next():
                self.escape()
        elif ctrl and e.keyval in (gdk.KEY_q, gdk.KEY_Q):
            self.close()
        elif ctrl and e.keyval in (gdk.KEY_c, gdk.KEY_C): self.done()
        elif ctrl and e.keyval in (gdk.KEY_o, gdk.KEY_O):
            self.request_open()
        elif ctrl and e.keyval in (gdk.KEY_d, gdk.KEY_D):
            self.request_open_dir()
        elif ctrl and e.keyval in (gdk.KEY_plus, gdk.KEY_equal, gdk.KEY_KP_Add):
            self.zoom("in")
        elif ctrl and e.keyval in (gdk.KEY_minus, gdk.KEY_KP_Subtract):
            self.zoom("out")
        elif ctrl and shift and e.keyval in (gdk.KEY_z, gdk.KEY_Z):
            if self.restore_prev_image_crop():
                self.g.log(_("Crop area reset to previous"))
            else:
                self.g.log(_("No previous crop area to restore"))
        elif ctrl and e.keyval in (gdk.KEY_z, gdk.KEY_Z):
            self.undo()
        elif ctrl and e.keyval in (gdk.KEY_y, gdk.KEY_Y):
            self.redo()
        elif ctrl and e.keyval in (gdk.KEY_s, gdk.KEY_S):
            self.toggle_split()
        elif e.string:
            if self.round_right_and_bottom:
                b_delta = self.round_y
                r_delta = self.round_x
            else:
                b_delta = r_delta = 1
            if e.string == 'n':
                if self._nav_can_next():
                    self.escape()
            elif e.string == 'q': self.close()
            elif e.string == 's': self.save_and_stay()
            elif e.string in ',<': self.g.rotate_selected('ccw')
            elif e.string in '.>': self.g.rotate_selected('cw')
            elif e.string in 'h':
                self.push_history()
                self.set_crop(self.top, max(0, self.left - self.round_x), self.right, self.bottom)
            elif e.string in 'j':
                self.push_history()
                self.set_crop(min(self.h, self.top + self.round_y), self.left, self.right, self.bottom)
            elif e.string in 'k':
                self.push_history()
                self.set_crop(max(0, self.top - self.round_y), self.left, self.right, self.bottom)
            elif e.string in 'l':
                self.push_history()
                self.set_crop(self.top, min(self.h, self.left + self.round_x), self.right, self.bottom)
            elif e.string in 'H':
                self.push_history()
                self.set_crop(self.top, self.left, max(0, self.right - r_delta), self.bottom)
            elif e.string in 'J':
                self.push_history()
                self.set_crop(self.top, self.left, self.right, min(self.h, self.bottom + b_delta))
            elif e.string in 'K':
                self.push_history()
                self.set_crop(self.top, self.left, self.right, max(0, self.bottom - b_delta))
            elif e.string in 'L':
                self.push_history()
                self.set_crop(self.top, self.left, min(self.w, self.right + r_delta), self.bottom)
            elif e.string == 'z': self.zoom("in")
            elif e.string == 'Z': self.zoom("out")

        # Don't know whether other event handlers need it too, but if
        # this doesn't return True (True prevents further handlers from
        # being invoked), a return somehow double-triggers self.done(),
        # skipping the next image in a multi-file invocation.  Not clear
        # what's going on, but this stops it.
        return True

    def _nav_can_previous(self):
        btn = self.g['toolbutton_prev']
        return btn is not None and btn.get_sensitive()

    def _nav_can_next(self):
        btn = self.g['toolbutton2']
        return btn is not None and btn.get_sensitive()

    def image_set(self):
        self.render()

    def render(self):
        if self.idle is None:
            self.idle = GLib.idle_add(self.do_render)

    def do_render(self):
        if not self.idle:
            return
        self.idle = None

        g = self.g
        i = g['image1']
        if not i:  # app shutting down
            return

        details = g['table1']
        details_row = getattr(g, 'details_row', None)
        show_chrome = True
        if hasattr(g, 'statusbar_visible'):
            show_chrome = g.statusbar_visible()

        if self.image is None:
            pixbuf = GdkPixbuf.Pixbuf.new_from_data('\0\0\0',
                GdkPixbuf.Colorspace.RGB, 0, 8, 1, 1, 3)
            i.set_from_pixbuf(pixbuf)
            if details is not None:
                details.hide()
            if details_row is not None:
                details_row.hide()
            if hasattr(g, 'update_split_fill_bar'):
                g.update_split_fill_bar()

        else:
            rendered = self.rendered()
            rendered = rendered.convert('RGB')
            i.set_size_request(*rendered.size)
            try:
                image_data = rendered.tostring()
            except:
                image_data = rendered.tobytes()
            pixbuf = GdkPixbuf.Pixbuf.new_from_data(image_data,
                GdkPixbuf.Colorspace.RGB, 0, 8,
                rendered.size[0], rendered.size[1], 3*rendered.size[0])

            tt, ll, rr, bb = self.get_corners()
            ratio = self.describe_ratio()

            g['pos_left'].set_text('%d' % ll)
            g['pos_right'].set_text('%d' % rr)
            g['pos_top'].set_text('%d' % tt)
            g['pos_bottom'].set_text('%d' % bb)
            g['pos_width'].set_text('%d' % (rr-ll))
            g['pos_height'].set_text('%d' % (bb-tt))
            g['pos_ratio'].set_text(self.describe_ratio())
            if show_chrome:
                if details is not None:
                    details.show()
                if details_row is not None:
                    details_row.show()
            else:
                if details is not None:
                    details.hide()
                if details_row is not None:
                    details_row.hide()
            if hasattr(g, 'update_split_fill_bar'):
                g.update_split_fill_bar()

        i.set_from_pixbuf(pixbuf)

        return False


    def wait(self):
        self.loop = GLib.MainLoop()
        self.result = -1
        self.loop.run()
        return self.result

display = gdk.Display().get_default()
# TODO: get the monitor where the mouse is, not necessarily #0.
wa = display.get_monitor(0).get_workarea()
max_h = wa.height - 192
max_w = wa.width - 64

def get_pointer(widget):
    window = widget.get_window()
    if window is None:
        return None
    display = window.get_display()
    pointer = display.get_default_seat().get_pointer()
    return window.get_device_position(pointer)

class App:
    def __init__(self, *, round_right_and_bottom=False, crop_subdir=False, files=[]):
        self.round_right_and_bottom = round_right_and_bottom
        self.settings = load_settings()
        if crop_subdir:
            self.settings["crop_subdir"] = True
        self.crop_subdir = self.settings["crop_subdir"]
        self.files = files
        self.builder = gtk.Builder()
        self.builder.add_from_file(gladefile)
        #self.glade = gtk.glade.XML(gladefile)
        self.drag = DragManager(self)
        self.setup_open_control()
        self.setup_menu()
        self.setup_split_fill_bar()
        self.setup_file_list()
        self.setup_toolbar_tooltips()
        self.setup_toolbar_visibility()
        self.setup_statusbar_visibility()
        self.setup_batch_progress()
        self.setup_deskew_bar()
        self.setup_zoom_control()
        self.task = CropTask(self)
        self.task.compress_mode = self.settings["compress"]
        self.dirchooser = None
        self.filechooser = None
        self.folderchooser = None
        self.last_dir = None
        self.pending_recent = None
        self.pending_jump = None
        self.names = list(files) if files else []
        self.current_idx = -1
        self.working_image = None
        self.memory_image_dirty = False
        # Per-file deskew (and similar) kept until Crop: abspath -> PIL Image.
        self.memory_edits = {}
        # Files dismissed with Next/Esc/jump without cropping (shown red/bold).
        self.skipped_paths = set()
        self._last_cropped_idx = -1
        self.update_recents_menu()
        self['window1'].set_title(_("Tranchilo"))
        self.apply_app_icon()
        self['window1'].maximize()
        for path in self.files:
            add_recent(self.settings, path)
        if self.files:
            self.update_recents_menu()
        self.update_file_list()

    def apply_app_icon(self):
        """Set window / taskbar icon from the Tranchilo logo."""
        logo = app_logo_path()
        if not logo:
            return
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file(logo)
        except Exception:
            return
        w = self['window1']
        if w is not None:
            w.set_icon(pixbuf)
        gtk.Window.set_default_icon(pixbuf)

    def __getitem__(self, name):
        return self.builder.get_object(name)

    def setup_open_control(self):
        """Toolbar Open button with dropdown for file / directory."""
        btn = self['toolbutton_open']
        if btn is None:
            return
        menu = gtk.Menu()
        item_file = gtk.MenuItem.new_with_label(_("Open File..."))
        item_dir = gtk.MenuItem.new_with_label(_("Open Directory..."))
        item_file.connect("activate", self.drag.request_open)
        item_dir.connect("activate", self.drag.request_open_dir)
        menu.append(item_file)
        menu.append(item_dir)
        menu.show_all()
        btn.set_menu(menu)
        btn.connect("clicked", self.drag.request_open)

    def setup_toolbar_tooltips(self):
        """Show keyboard shortcuts when hovering toolbar buttons."""
        tips = (
            ('toolbutton_open',
             _("Open File… (Ctrl+O)\nOpen Directory… (Ctrl+D)")),
            ('toolbutton_split', _("Toggle split mode (Ctrl+S)")),
            ('toolbutton_prev', _("Previous image (↑)")),
            ('toolbutton2', _("Next image (↓ / Esc)")),
            ('toolbutton3', _("Rotate left (,)")),
            ('toolbutton4', _("Rotate right (.)")),
            ('toolbutton_deskew',
             _("Deskew current page (dialog).\n"
               "With several Files selected: auto-deskew all in memory "
               "(no confirmation; Crop to save)")),
        )
        for name, text in tips:
            btn = self[name]
            if btn is not None:
                btn.set_tooltip_text(text)
        self.update_crop_button_tooltip()

    def update_crop_button_tooltip(self):
        btn = self['toolbutton1']
        if btn is None:
            return
        if getattr(self.drag, 'split_mode', False):
            btn.set_tooltip_text(_("Crop & Split (Ctrl+C / Enter)"))
        else:
            btn.set_tooltip_text(_("Crop (Ctrl+C / Enter)"))

    def setup_split_fill_bar(self):
        """Put crop details (+ split fill) just above the status bar."""
        table = self['table1']
        vbox = self['vbox1']
        status = self['statusbar1']
        if table is None or vbox is None:
            self.split_fill_bar = None
            return

        self.split_fill_check = gtk.CheckButton.new_with_label(
            _("Fill with transparency (PNG)")
        )
        # Stored setting is inverted: split_fill_missing=True means solid colour.
        self.split_fill_check.set_active(
            not self.settings.get("split_fill_missing", True))
        self.split_fill_check.connect(
            "toggled", self.on_split_fill_check_toggled)

        self.split_fill_color_label = gtk.Label(label=_("Fill color:"))
        self.split_fill_color_label.set_xalign(0)
        self.split_fill_color_btn = gtk.ColorButton()
        self.split_fill_color_btn.set_title(_("Fill color"))
        self.split_fill_color_btn.connect(
            "color-set", self.on_split_fill_color_set)
        self._sync_split_fill_color_button()

        self.split_fill_bar = gtk.Box(
            orientation=gtk.Orientation.HORIZONTAL, spacing=8)
        self.split_fill_bar.set_margin_start(4)
        self.split_fill_bar.set_valign(gtk.Align.CENTER)
        self.split_fill_bar.pack_start(self.split_fill_check, False, False, 0)
        self.split_fill_bar.pack_start(
            self.split_fill_color_label, False, False, 0)
        self.split_fill_bar.pack_start(
            self.split_fill_color_btn, False, False, 0)
        # Keep hidden until an intermediate vertex exists; show children
        # explicitly in update_split_fill_bar (no_show_all skips them).
        self.split_fill_bar.set_no_show_all(True)
        self.split_fill_bar.hide()

        details_row = gtk.Box(orientation=gtk.Orientation.HORIZONTAL, spacing=16)
        details_row.set_margin_start(4)
        details_row.set_margin_end(4)
        vbox.remove(table)
        details_row.pack_start(self.split_fill_bar, False, False, 0)
        details_row.pack_start(table, True, True, 0)
        vbox.pack_start(details_row, False, True, 4)
        # Sit directly above the status bar.
        if status is not None:
            try:
                sb_idx = list(vbox.get_children()).index(status)
                vbox.reorder_child(details_row, sb_idx)
            except ValueError:
                pass
        details_row.show()
        # table1 / details_row visibility is controlled by do_render.
        self.details_row = details_row

    def setup_toolbar_visibility(self):
        """View → Show toolbar checkbox; persist preference."""
        item = self['menuitem_show_toolbar']
        show = bool(self.settings.get("show_toolbar", True))
        if item is not None:
            item.set_active(show)
            item.connect('toggled', self.on_show_toolbar_toggled)
        self._apply_toolbar_visibility(show)

    def on_show_toolbar_toggled(self, item):
        show = bool(item.get_active())
        self.settings["show_toolbar"] = show
        save_settings(self.settings)
        self._apply_toolbar_visibility(show)

    def _apply_toolbar_visibility(self, show):
        toolbar = self['toolbar1']
        if toolbar is None:
            return
        if show:
            toolbar.show()
        else:
            toolbar.hide()

    def setup_statusbar_visibility(self):
        """View → Show status bar checkbox; persist preference."""
        item = self['menuitem_show_statusbar']
        show = bool(self.settings.get("show_statusbar", True))
        if item is not None:
            item.set_active(show)
            item.connect('toggled', self.on_show_statusbar_toggled)
        self._apply_statusbar_visibility(show)

    def on_show_statusbar_toggled(self, item):
        show = bool(item.get_active())
        self.settings["show_statusbar"] = show
        save_settings(self.settings)
        self._apply_statusbar_visibility(show)

    def _apply_statusbar_visibility(self, show):
        """Show/hide status bar and the crop details row above it."""
        status = self['statusbar1']
        details_row = getattr(self, 'details_row', None)
        details = self['table1']
        if status is not None:
            if show:
                status.show()
            else:
                status.hide()
        if not show:
            if details_row is not None:
                details_row.hide()
            if details is not None:
                details.hide()
            return
        # Re-show details only when an image is loaded (same as do_render).
        drag = getattr(self, 'drag', None)
        has_image = drag is not None and getattr(drag, 'image', None) is not None
        if has_image:
            if details is not None:
                details.show()
            if details_row is not None:
                details_row.show()
            if hasattr(self, 'update_split_fill_bar'):
                self.update_split_fill_bar()
        else:
            if details is not None:
                details.hide()
            if details_row is not None:
                details_row.hide()

    def statusbar_visible(self):
        """True when View → Show status bar is enabled."""
        return bool(self.settings.get("show_statusbar", True))

    def setup_batch_progress(self):
        """Progress bar above the status bar for non-blocking batch jobs."""
        vbox = self['vbox1']
        status = self['statusbar1']
        self._batch_busy = False
        self._crop_pending = 0
        self._crop_done = 0
        self._crop_total = 0
        self._crop_saving = {}
        self._crop_pies = {}
        self._crop_monitor_id = None
        self._title_base = _("Tranchilo")
        self._title_resource_suffix = ""
        self.batch_progress = gtk.ProgressBar()
        self.batch_progress.set_show_text(True)
        self.batch_progress.set_no_show_all(True)
        self.batch_progress.hide()
        if vbox is None:
            return
        vbox.pack_start(self.batch_progress, False, False, 2)
        if status is not None:
            try:
                sb_idx = list(vbox.get_children()).index(status)
                vbox.reorder_child(self.batch_progress, sb_idx)
            except ValueError:
                pass

    def setup_deskew_bar(self):
        """Deskew controls live in a floating dialog (angle + Apply)."""
        self._deskew_ui_guard = False
        self.deskew_bar = None
        self.deskew_dialog = None
        self.deskew_auto_btn = None
        self.deskew_manual_btn = None
        self.deskew_angle_spin = None
        self.deskew_apply_btn = None
        self.deskew_cancel_btn = None
        self.deskew_angle_label = None

    def setup_zoom_control(self):
        """Toolbar: 'Zoom xx %' label plus clickable − / + buttons (±5%)."""
        self.zoom_label = None
        self.zoom_minus_btn = None
        self.zoom_plus_btn = None
        item = self['toolitem_zoom']
        if item is None:
            return
        box = gtk.Box(orientation=gtk.Orientation.HORIZONTAL, spacing=4)
        box.set_margin_start(4)
        box.set_margin_end(4)

        label = gtk.Label(label=_("Zoom — %"))
        label.set_xalign(0.0)

        minus = gtk.Button(label="−")
        minus.set_sensitive(False)
        minus.set_tooltip_text(_("Zoom out 2% (Z / Ctrl+-)"))
        minus.connect('clicked', lambda *a: self.drag.zoom("out"))

        plus = gtk.Button(label="+")
        plus.set_sensitive(False)
        plus.set_tooltip_text(_("Zoom in 2% (z / Ctrl++)"))
        plus.connect('clicked', lambda *a: self.drag.zoom("in"))

        box.pack_start(label, False, False, 0)
        box.pack_start(minus, False, False, 0)
        box.pack_start(plus, False, False, 0)
        box.show_all()
        item.add(box)
        self.zoom_label = label
        self.zoom_minus_btn = minus
        self.zoom_plus_btn = plus

    def _ensure_deskew_dialog(self):
        """Create the deskew dialog once; reuse while the app runs."""
        if getattr(self, 'deskew_dialog', None) is not None:
            return self.deskew_dialog

        dialog = gtk.Dialog(
            title=_("Deskew"),
            transient_for=self['window1'],
            modal=False,
            destroy_with_parent=True,
        )
        dialog.set_resizable(False)
        dialog.set_keep_above(True)
        dialog.set_deletable(True)
        dialog.connect('delete-event', self._on_deskew_dialog_delete)

        box = dialog.get_content_area()
        box.set_spacing(10)
        box.set_margin_start(14)
        box.set_margin_end(14)
        box.set_margin_top(12)
        box.set_margin_bottom(8)

        self.deskew_angle_label = gtk.Label()
        self.deskew_angle_label.set_xalign(0.0)
        self._deskew_update_angle_label(0.0)

        row = gtk.Box(orientation=gtk.Orientation.HORIZONTAL, spacing=8)
        self.deskew_auto_btn = gtk.ToggleButton(label=_("Auto"))
        self.deskew_manual_btn = gtk.ToggleButton(label=_("Manual"))
        self.deskew_auto_btn.set_active(True)
        self.deskew_angle_spin = gtk.SpinButton.new_with_range(-45.0, 45.0, 0.05)
        self.deskew_angle_spin.set_digits(2)
        self.deskew_angle_spin.set_value(0.0)
        self.deskew_angle_spin.set_width_chars(7)
        row.pack_start(self.deskew_auto_btn, False, False, 0)
        row.pack_start(self.deskew_manual_btn, False, False, 0)
        row.pack_start(gtk.Label(label=_("Angle:")), False, False, 0)
        row.pack_start(self.deskew_angle_spin, False, False, 0)
        row.pack_start(gtk.Label(label=_("°")), False, False, 0)

        hint = gtk.Label(
            label=_("Drag the blue handles to rotate, then Apply.\n"
                    "Apply keeps the rotation in memory so you can crop."))
        hint.set_xalign(0.0)
        hint.set_line_wrap(True)

        box.pack_start(self.deskew_angle_label, False, False, 0)
        box.pack_start(row, False, False, 0)
        box.pack_start(hint, False, False, 0)

        self.deskew_cancel_btn = dialog.add_button(_("_Cancel"), gtk.ResponseType.CANCEL)
        self.deskew_apply_btn = dialog.add_button(_("_Apply"), gtk.ResponseType.APPLY)
        dialog.set_default_response(gtk.ResponseType.APPLY)

        self.deskew_auto_btn.connect('toggled', self.on_deskew_auto_toggled)
        self.deskew_manual_btn.connect('toggled', self.on_deskew_manual_toggled)
        self.deskew_angle_spin.connect('value-changed', self.on_deskew_spin_changed)
        dialog.connect('response', self._on_deskew_dialog_response)

        self.deskew_dialog = dialog
        return dialog

    def _deskew_update_angle_label(self, angle):
        lbl = getattr(self, 'deskew_angle_label', None)
        if lbl is not None:
            lbl.set_markup(
                _("<b>Rotation:</b> %.2f°") % float(angle))

    def _on_deskew_dialog_response(self, dialog, response):
        if response == gtk.ResponseType.APPLY:
            self.apply_deskew_in_memory()
        elif response in (
                gtk.ResponseType.CANCEL, gtk.ResponseType.DELETE_EVENT,
                gtk.ResponseType.CLOSE):
            self.set_deskew_mode(False)

    def _on_deskew_dialog_delete(self, dialog, event):
        self.set_deskew_mode(False)
        return True

    def _show_deskew_dialog(self):
        dialog = self._ensure_deskew_dialog()
        dialog.show_all()
        dialog.present()

    def _hide_deskew_dialog(self):
        dialog = getattr(self, 'deskew_dialog', None)
        if dialog is not None:
            dialog.hide()

    def on_deskew_toggled(self, btn):
        if btn.get_active():
            indices = self.get_file_list_selected_indices()
            if len(indices) > 1:
                # Multi-select: auto-deskew in memory; do not open the dialog.
                btn.handler_block_by_func(self.on_deskew_toggled)
                try:
                    btn.set_active(False)
                finally:
                    btn.handler_unblock_by_func(self.on_deskew_toggled)
                self._start_batch_deskew(indices)
                return
        self.set_deskew_mode(bool(btn.get_active()))

    def set_deskew_mode(self, active):
        drag = self.drag
        btn = self['toolbutton_deskew']
        if not active:
            drag.deskew_mode = False
            drag.deskew_angle = 0.0
            self._hide_deskew_dialog()
            if btn is not None and btn.get_active():
                btn.handler_block_by_func(self.on_deskew_toggled)
                try:
                    btn.set_active(False)
                finally:
                    btn.handler_unblock_by_func(self.on_deskew_toggled)
            drag.render()
            self.log(_("Deskew cancelled"))
            return

        if drag.image is None:
            if btn is not None:
                btn.handler_block_by_func(self.on_deskew_toggled)
                try:
                    btn.set_active(False)
                finally:
                    btn.handler_unblock_by_func(self.on_deskew_toggled)
            self.log(_("Open an image to deskew"))
            return

        # Leave split mode while deskewing.
        split_btn = self['toolbutton_split']
        if split_btn is not None and split_btn.get_active():
            split_btn.set_active(False)

        self._ensure_deskew_dialog()
        drag.deskew_mode = True
        drag.deskew_auto = True
        self._show_deskew_dialog()
        self._deskew_set_auto_ui()
        self._deskew_sync_spin(0.0)
        self.log(_("Detecting skew…"))
        # Auto-detect on a background thread so the UI stays responsive.
        src = getattr(drag, 'copy_of_original', None) or drag.image

        def worker():
            try:
                angle = detect_skew_angle(src)
            except Exception:
                angle = 0.0
            GLib.idle_add(self._on_deskew_detected, angle)

        threading.Thread(target=worker, daemon=True).start()

    def _memory_edit_key(self, path):
        return os.path.abspath(path) if path else None

    def store_memory_edit(self, path, image):
        """Keep a per-file in-memory image until Crop saves it."""
        key = self._memory_edit_key(path)
        if not key or image is None:
            return
        self.memory_edits[key] = image

    def clear_memory_edit(self, path):
        key = self._memory_edit_key(path)
        if key:
            self.memory_edits.pop(key, None)

    def get_memory_edit(self, path):
        key = self._memory_edit_key(path)
        if not key:
            return None
        return self.memory_edits.get(key)

    def _copy_pil_with_meta(self, src):
        """Copy a PIL image and preserve format/info used by later saves."""
        out = src.copy()
        if getattr(src, 'format', None):
            out.format = src.format
        if getattr(src, 'info', None):
            out.info = dict(src.info)
        return out

    def _start_batch_deskew(self, indices):
        """Auto-deskew selected files into memory (no confirmation, no disk write)."""
        if getattr(self, '_batch_busy', False):
            self.log(_("A batch operation is already running"))
            return
        if not indices:
            return
        items = [
            (i, self.names[i]) for i in indices if 0 <= i < len(self.names)]
        n = len(items)
        if n < 2:
            return
        current = getattr(self, 'current_idx', -1)
        reload_current = current in {i for i, _ in items}

        self._batch_busy = True
        if not getattr(self, '_crop_pies', None):
            self._crop_pies = {}
        self._deskew_progress = {i for i, _ in items}
        for idx, _path in items:
            self._crop_pies[idx] = self._progress_pie_pixbuf(0.05)
            self._file_list_row_changed(idx)

        bar = getattr(self, 'batch_progress', None)
        if bar is not None:
            bar.set_fraction(0.0)
            bar.set_text(_("Deskewing 0/%d…") % n)
            bar.show()
        self.log(_("Auto-deskewing %d pages in memory…") % n)

        def worker():
            errors = []
            applied = 0
            skipped = 0
            for i, (idx, path) in enumerate(items):
                GLib.idle_add(self._on_batch_deskew_item_start, idx)
                err = None
                angle = 0.0
                rotated = None
                try:
                    img = Image.open(path)
                    src = self._copy_pil_with_meta(img)
                    try:
                        img.close()
                    except Exception:
                        pass
                    angle = float(detect_skew_angle(src))
                    if abs(angle) >= 1e-4:
                        rotated = rotate_image(src, angle, expand=True)
                        if getattr(src, 'format', None):
                            rotated.format = src.format
                        if getattr(src, 'info', None):
                            rotated.info = dict(src.info)
                except Exception as detail:
                    err = str(detail)
                if err:
                    errors.append("%s: %s" % (os.path.basename(path), err))
                elif rotated is None or abs(float(angle)) < 1e-4:
                    skipped += 1
                else:
                    applied += 1
                done = i + 1
                GLib.idle_add(
                    self._on_batch_deskew_item_done,
                    idx, path, rotated, angle, err, done, n)
            GLib.idle_add(
                self._on_batch_deskew_done, errors, applied, skipped, n,
                reload_current)

        threading.Thread(target=worker, daemon=True).start()

    def _on_batch_deskew_item_start(self, idx):
        """Mark this Files row as the one currently deskewing."""
        if not getattr(self, '_crop_pies', None):
            self._crop_pies = {}
        self._crop_pies[idx] = self._progress_pie_pixbuf(0.4)
        self._file_list_row_changed(idx)
        return False

    def _on_batch_deskew_item_done(self, idx, path, rotated, angle, err, done, n):
        """Apply one deskew result and fill that row's progress pie to done."""
        if err:
            pass
        elif rotated is None or abs(float(angle or 0.0)) < 1e-4:
            self.clear_memory_edit(path)
        else:
            self.store_memory_edit(path, rotated)

        if not getattr(self, '_crop_pies', None):
            self._crop_pies = {}
        self._crop_pies[idx] = self._progress_pie_pixbuf(1.0)
        self._file_list_row_changed(idx)

        # Drop the pie so the final status icon (memory deskew / empty) shows.
        self._crop_pies.pop(idx, None)
        prog = getattr(self, '_deskew_progress', None)
        if prog is not None:
            prog.discard(idx)
        self.refresh_file_list_indices([idx])

        bar = getattr(self, 'batch_progress', None)
        if bar is not None:
            bar.set_fraction(done / float(max(n, 1)))
            bar.set_text(
                _("Deskewing %d/%d: %s") % (done, n, os.path.basename(path)))
        self.log(_("Deskewing %d/%d…") % (done, n))
        return False

    def _on_batch_deskew_done(self, errors, applied, skipped, n, reload_current):
        self._batch_busy = False
        # Clear any leftover pies from a cancelled/partial batch.
        for idx in list(getattr(self, '_deskew_progress', set()) or []):
            if getattr(self, '_crop_pies', None):
                self._crop_pies.pop(idx, None)
            self.refresh_file_list_indices([idx])
        self._deskew_progress = set()

        bar = getattr(self, 'batch_progress', None)
        if bar is not None:
            bar.hide()
            bar.set_fraction(0.0)
            bar.set_text("")

        if errors:
            self.show_error(
                _("Some deskews failed:\n%s") % "\n".join(errors[:12]),
                title=_("Deskew error"))
        self.log(
            _("Deskewed %d in memory, %d already straight (Crop to save)")
            % (applied, skipped))

        if reload_current and getattr(self, 'current_idx', -1) >= 0:
            self.drag.request_jump(self.current_idx)
        return False

    def _on_deskew_detected(self, angle):
        if not getattr(self.drag, 'deskew_mode', False):
            return False
        self.drag.set_deskew_angle(angle)
        self._deskew_sync_spin(angle)
        self.log(_("Deskew angle: %.2f°") % angle)
        return False

    def _deskew_set_auto_ui(self):
        if self.deskew_auto_btn is None:
            return
        self._deskew_ui_guard = True
        try:
            self.deskew_auto_btn.set_active(True)
            self.deskew_manual_btn.set_active(False)
            self.deskew_angle_spin.set_sensitive(False)
            self.drag.deskew_auto = True
        finally:
            self._deskew_ui_guard = False

    def _deskew_set_manual_ui(self):
        if self.deskew_manual_btn is None:
            return
        self._deskew_ui_guard = True
        try:
            self.deskew_auto_btn.set_active(False)
            self.deskew_manual_btn.set_active(True)
            self.deskew_angle_spin.set_sensitive(True)
            self.drag.deskew_auto = False
        finally:
            self._deskew_ui_guard = False

    def on_deskew_auto_toggled(self, btn):
        if self._deskew_ui_guard or not btn.get_active():
            return
        self._deskew_set_auto_ui()
        src = getattr(self.drag, 'copy_of_original', None) or self.drag.image
        if src is None:
            return
        self.log(_("Detecting skew…"))

        def worker():
            try:
                angle = detect_skew_angle(src)
            except Exception:
                angle = 0.0
            GLib.idle_add(self._on_deskew_detected, angle)

        threading.Thread(target=worker, daemon=True).start()

    def on_deskew_manual_toggled(self, btn):
        if self._deskew_ui_guard or not btn.get_active():
            return
        self._deskew_set_manual_ui()

    def on_deskew_spin_changed(self, spin):
        if self._deskew_ui_guard:
            return
        if not getattr(self.drag, 'deskew_mode', False):
            return
        self.drag.deskew_auto = False
        self._deskew_set_manual_ui()
        angle = spin.get_value()
        self.drag.set_deskew_angle(angle)
        self._deskew_update_angle_label(angle)

    def _deskew_sync_spin(self, angle):
        spin = getattr(self, 'deskew_angle_spin', None)
        if spin is None:
            self._deskew_update_angle_label(angle)
            return
        self._deskew_ui_guard = True
        try:
            spin.set_value(float(angle))
        finally:
            self._deskew_ui_guard = False
        self._deskew_update_angle_label(angle)

    def apply_deskew(self, *_args):
        """Toolbar/dialog Apply: keep rotation in memory (do not overwrite file)."""
        self.apply_deskew_in_memory()

    def apply_deskew_in_memory(self):
        """Bake the preview angle into the working image; return True on success."""
        drag = self.drag
        if not getattr(drag, 'deskew_mode', False):
            return False
        if not hasattr(drag, 'copy_of_original') or drag.copy_of_original is None:
            self.set_deskew_mode(False)
            return False
        angle = float(drag.deskew_angle)
        if abs(angle) < 1e-4:
            self.log(_("Angle is 0° — nothing to apply"))
            self._leave_deskew_mode_keep_image()
            return True

        self.log(_("Applying deskew %.2f° in memory…") % angle)
        try:
            src = drag.copy_of_original
            rotated = rotate_image(src, angle, expand=True)
            # Keep format metadata for later save decisions.
            if getattr(src, 'format', None):
                rotated.format = src.format
            if getattr(src, 'info', None):
                rotated.info = dict(src.info)
        except Exception as detail:
            self.show_error(str(detail), title=_("Deskew error"))
            return False

        saved_rotation = getattr(drag, '_rotation', 1) or 1
        pct = getattr(drag, 'zoom_percent', None)
        if pct is None:
            pct = zoom_percent_from_scale(getattr(drag, 'scale', 1) or 1)

        drag.copy_of_original = rotated
        self.working_image = rotated
        self.memory_image_dirty = True
        if getattr(self, 'current_idx', -1) >= 0 and self.current_idx < len(self.names):
            self.store_memory_edit(self.names[self.current_idx], rotated)
            self.refresh_file_list_indices([self.current_idx])

        drag.w, drag.h = rotated.size
        try:
            drag.round_x, drag.round_y = image_round(rotated)
        except Exception:
            drag.round_x, drag.round_y = 1, 1

        # Rebuild display at height-fill zoom (image size changed after deskew).
        pct = self.default_height_zoom_percent(drag.w, drag.h)
        fit_pct = ZOOM_MIN_PERCENT
        scale = scale_from_zoom_percent(pct)
        thumbnail = make_zoom_thumbnail(rotated, pct)
        drag._keep_history_on_set_image = True
        try:
            drag.image = thumbnail
            drag.rotation = 1
            if saved_rotation in (3, 6, 8):
                while drag.rotation != saved_rotation:
                    drag.rotate_ccw()
            drag.scale = scale
            drag.zoom_percent = pct
            drag.fit_zoom_percent = fit_pct
            drag.fit_scale = scale_from_zoom_percent(fit_pct)
            drag.split_customized = False
            drag.set_crop(0, 0, drag.w, drag.h)
            drag._reset_split_points()
        finally:
            drag._keep_history_on_set_image = False

        drag.clear_history()
        self._leave_deskew_mode_keep_image()
        self.update_zoom_buttons()
        self.log(_("Deskew applied in memory (%.2f°) — crop when ready") % angle)
        return True

    def _leave_deskew_mode_keep_image(self):
        """Exit deskew UI without discarding the (possibly updated) image."""
        drag = self.drag
        drag.deskew_mode = False
        drag.deskew_angle = 0.0
        self._hide_deskew_dialog()
        btn = self['toolbutton_deskew']
        if btn is not None and btn.get_active():
            btn.handler_block_by_func(self.on_deskew_toggled)
            try:
                btn.set_active(False)
            finally:
                btn.handler_unblock_by_func(self.on_deskew_toggled)
        drag.render()

    def setup_file_list(self):
        """Right-hand list of opened files with crop/split status icons."""
        scroll = self['scrolledwindow1']
        vbox = self['vbox1']
        self.file_store = None
        self.file_tree = None
        self._file_list_updating = False
        if scroll is None or vbox is None:
            return

        self.file_store = gtk.ListStore(str, str, int)  # icon, name, index
        tree = gtk.TreeView(model=self.file_store)
        tree.set_headers_visible(False)
        tree.set_activate_on_single_click(True)

        icon_r = gtk.CellRendererPixbuf()
        name_r = gtk.CellRendererText()
        name_r.set_property('ellipsize', Pango.EllipsizeMode.END)

        col_icon = gtk.TreeViewColumn()
        col_icon.pack_start(icon_r, False)
        col_icon.set_sizing(gtk.TreeViewColumnSizing.FIXED)
        col_icon.set_fixed_width(28)
        col_icon.set_cell_data_func(icon_r, self._file_list_icon_cell_data)

        col_name = gtk.TreeViewColumn()
        col_name.pack_start(name_r, True)
        col_name.set_cell_data_func(name_r, self._file_list_name_cell_data)
        col_name.set_expand(True)

        tree.append_column(col_icon)
        tree.append_column(col_name)
        tree.set_can_focus(True)
        sel = tree.get_selection()
        sel.set_mode(gtk.SelectionMode.MULTIPLE)
        tree.set_rubber_banding(True)
        sel.connect('changed', self.on_file_list_selection_changed)
        tree.connect('button-press-event', self.on_file_list_button_press)
        tree.connect('key-press-event', self.on_file_list_key_press)

        self.file_list_title = gtk.Label(label=_("Files (0)"))
        self.file_list_title.set_xalign(0.0)
        self.file_list_title.set_hexpand(True)

        refresh_img = gtk.Image.new_from_icon_name(
            'view-refresh', gtk.IconSize.BUTTON)
        refresh_btn = gtk.Button()
        refresh_btn.set_image(refresh_img)
        refresh_btn.set_relief(gtk.ReliefStyle.NONE)
        refresh_btn.set_tooltip_text(
            _("Refresh file list and crop/split status icons"))
        refresh_btn.connect('clicked', self.refresh_file_list)

        header = gtk.Box(orientation=gtk.Orientation.HORIZONTAL, spacing=4)
        header.set_margin_start(4)
        header.set_margin_end(2)
        header.set_margin_top(2)
        header.set_margin_bottom(2)
        header.pack_start(self.file_list_title, True, True, 0)
        header.pack_end(refresh_btn, False, False, 0)

        file_scroll = gtk.ScrolledWindow()
        file_scroll.set_policy(gtk.PolicyType.AUTOMATIC, gtk.PolicyType.AUTOMATIC)
        file_scroll.set_shadow_type(gtk.ShadowType.IN)
        file_scroll.set_size_request(220, -1)
        file_scroll.add(tree)

        side = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=0)
        side.set_size_request(220, -1)
        side.pack_start(header, False, False, 0)
        side.pack_start(file_scroll, True, True, 0)

        paned = gtk.Paned(orientation=gtk.Orientation.HORIZONTAL)
        try:
            scroll_idx = list(vbox.get_children()).index(scroll)
        except ValueError:
            scroll_idx = -1
        vbox.remove(scroll)
        # resize=True on image; do not shrink the Files strip to zero width.
        paned.pack1(scroll, True, True)
        paned.pack2(side, False, False)
        vbox.pack_start(paned, True, True, 0)
        if scroll_idx >= 0:
            vbox.reorder_child(paned, scroll_idx)
        paned.show_all()
        self.file_tree = tree
        self.file_paned = paned
        self.file_tree.set_has_tooltip(True)
        self.file_tree.connect('query-tooltip', self.on_file_list_query_tooltip)
        self._file_tooltip_connected = True
        self._file_paned_placed = False
        paned.connect('size-allocate', self._on_file_paned_size_allocate)
        self.update_file_list_title()

    def _on_file_paned_size_allocate(self, paned, allocation):
        """Place the divider once the paned has a real width (after map/maximize)."""
        if getattr(self, '_file_paned_placed', False):
            return
        width = allocation.width
        if width < 400:
            return
        self._file_paned_placed = True
        # Leave ~240px for the Files sidebar on the right.
        paned.set_position(max(width - 240, width * 2 // 3))

    def _status_icon_name(self, status, path=None):
        if status == "split":
            return "view-dual"
        if status == "crop":
            return "edit-cut"
        if path and self.get_memory_edit(path) is not None:
            return "object-rotate-right"
        return ""

    def _file_list_icon_cell_data(self, col, cell, model, it, *a):
        """Show a progress pie while saving; otherwise the crop/split icon."""
        idx = model[it][2]
        pie = getattr(self, '_crop_pies', {}).get(idx)
        if pie is not None:
            cell.set_property('icon-name', None)
            cell.set_property('pixbuf', pie)
        else:
            cell.set_property('pixbuf', None)
            cell.set_property('icon-name', model[it][0] or None)

    def _file_list_name_cell_data(self, col, cell, model, it, *a):
        """Render basename; uncropped gaps before later crops are bold red."""
        idx = model[it][2]
        name = model[it][1] or ""
        path = self.names[idx] if 0 <= idx < len(self.names) else None
        highlight = bool(path and self.is_skipped_gap(path, idx))
        # Markup survives dark themes better than CellRendererText.foreground.
        esc = GLib.markup_escape_text(name)
        if highlight:
            cell.set_property(
                'markup',
                '<span foreground="#ff4444"><b>%s</b></span>' % esc)
        else:
            cell.set_property('markup', esc)

    def _refresh_last_cropped_index(self):
        """Cache the highest Files index that already has crop/split output."""
        last = -1
        crop_subdir = bool(self.crop_subdir)
        for i, path in enumerate(getattr(self, 'names', []) or []):
            if crop_output_status(path, crop_subdir) in ("crop", "split"):
                last = i
        self._last_cropped_idx = last
        return last

    def is_skipped_gap(self, path, idx=None):
        """True when this file has no crop/split but a later list item does.

        Also true for session skips (Next/Esc/jump) until that file is cropped.
        """
        if not path:
            return False
        if idx is None:
            try:
                idx = self.names.index(path)
            except ValueError:
                return self.is_skipped(path)
        if idx < 0 or idx >= len(self.names):
            return False
        if crop_output_status(path, bool(self.crop_subdir)) in ("crop", "split"):
            return False
        last = getattr(self, '_last_cropped_idx', None)
        if last is None:
            last = self._refresh_last_cropped_index()
        if idx < last:
            return True
        return self.is_skipped(path)

    def is_skipped(self, path):
        key = self._memory_edit_key(path)
        return bool(key and key in getattr(self, 'skipped_paths', ()))

    def mark_skipped(self, path, idx=None):
        """Remember a file dismissed without cropping; refresh its Files row."""
        key = self._memory_edit_key(path)
        if not key:
            return
        self.skipped_paths.add(key)
        if idx is None:
            try:
                idx = self.names.index(path)
            except ValueError:
                for i, name in enumerate(self.names):
                    if self._memory_edit_key(name) == key:
                        idx = i
                        break
        if idx is not None:
            self._file_list_row_changed(idx)

    def clear_skipped(self, path=None):
        """Clear one skipped marker, or all when path is None."""
        if path is None:
            self.skipped_paths.clear()
            return
        key = self._memory_edit_key(path)
        if key:
            self.skipped_paths.discard(key)

    def _redraw_file_list_names(self):
        """Re-evaluate red/bold name styling after crop status changes."""
        self._refresh_last_cropped_index()
        tree = getattr(self, 'file_tree', None)
        if tree is not None:
            tree.queue_draw()

    def _progress_pie_pixbuf(self, fraction, size=16):
        """Draw a filled circular pie (0–1) for the Files list status column."""
        fraction = max(0.0, min(1.0, float(fraction)))
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
        cr = cairo.Context(surface)
        cx = cy = size / 2.0
        radius = (size / 2.0) - 1.0
        # Empty track
        cr.set_source_rgba(0.45, 0.45, 0.45, 0.85)
        cr.arc(cx, cy, radius, 0, 2 * math.pi)
        cr.fill()
        if fraction > 0.001:
            cr.set_source_rgba(0.25, 0.72, 0.95, 1.0)
            cr.move_to(cx, cy)
            cr.arc(
                cx, cy, radius,
                -math.pi / 2.0,
                -math.pi / 2.0 + 2.0 * math.pi * fraction)
            cr.close_path()
            cr.fill()
        # Outer ring
        cr.set_source_rgba(0.15, 0.15, 0.15, 0.9)
        cr.set_line_width(1.0)
        cr.arc(cx, cy, radius, 0, 2 * math.pi)
        cr.stroke()
        return gdk.pixbuf_get_from_surface(surface, 0, 0, size, size)

    def _file_list_row_changed(self, idx):
        """Force a redraw of one Files row (e.g. after updating its pie)."""
        it = self._file_list_iter_for_index(idx)
        if it is None or self.file_store is None:
            return
        path = self.file_store.get_path(it)
        self.file_store.row_changed(path, it)

    def _estimate_save_seconds(self, image_name):
        """Rough duration guess for ImageMagick/jpegtran saves (for pie fill)."""
        try:
            size = os.path.getsize(image_name)
        except OSError:
            size = 25 * 1024 * 1024
        # Large TIFF re-encodes are often a few MB/s effective throughput.
        return max(4.0, min(180.0, size / (3.5 * 1024 * 1024)))

    def _status_tooltip(self, path, status):
        base = os.path.basename(path)
        if status == "split":
            return _("%s — split output found (-A/-B)") % base
        if status == "crop":
            return _("%s — cropped output found") % base
        if self.get_memory_edit(path) is not None:
            return _("%s — deskewed in memory (Crop to save)") % base
        if self.is_skipped_gap(path):
            return _("%s — skipped without crop") % base
        return base

    def _file_list_iter_for_index(self, idx):
        """Return TreeIter for list row with given file index, or None."""
        if self.file_store is None or idx < 0:
            return None
        # Indices match row order while store and names stay in sync.
        try:
            row = self.file_store[idx]
            if row[2] == idx:
                return row.iter
        except (IndexError, ValueError, TypeError):
            pass
        it = self.file_store.get_iter_first()
        while it is not None:
            if self.file_store[it][2] == idx:
                return it
            it = self.file_store.iter_next(it)
        return None

    def refresh_file_list_indices(self, indices):
        """Refresh crop/split icons for specific file indices only."""
        if self.file_store is None or not indices:
            return False
        crop_subdir = bool(self.crop_subdir)
        for idx in indices:
            if idx is None or idx < 0 or idx >= len(self.names):
                continue
            it = self._file_list_iter_for_index(idx)
            if it is None:
                continue
            path = self.names[idx]
            status = crop_output_status(path, crop_subdir)
            self.file_store[it][0] = self._status_icon_name(status, path)
            self.file_store[it][1] = os.path.basename(path)
        # A new crop further down must turn earlier uncropped names red.
        self._redraw_file_list_names()
        return False

    def rebuild_file_list(self, current_idx=None):
        """Rebuild the side list from self.names (call when names change)."""
        if self.file_store is None:
            return
        if current_idx is None:
            current_idx = getattr(self, 'current_idx', -1)
        self._file_list_updating = True
        try:
            self.file_store.clear()
            crop_subdir = bool(self.crop_subdir)
            select_path = None
            for i, path in enumerate(self.names):
                status = crop_output_status(path, crop_subdir)
                icon = self._status_icon_name(status, path)
                row = self.file_store.append(
                    (icon, os.path.basename(path), i))
                if i == current_idx:
                    select_path = self.file_store.get_path(row)
            sel = self.file_tree.get_selection() if self.file_tree else None
            if sel is not None:
                sel.unselect_all()
                if select_path is not None:
                    sel.select_path(select_path)
                    self.file_tree.scroll_to_cell(
                        select_path, None, True, 0.5, 0.0)
        finally:
            self._file_list_updating = False
        self._refresh_last_cropped_index()
        self.update_file_list_title()

    def update_file_list_title(self):
        label = getattr(self, 'file_list_title', None)
        if label is None:
            return
        label.set_text(_("Files (%d)") % len(getattr(self, 'names', []) or []))

    def sync_file_list_selection(self, current_idx, refresh_from_idx=None):
        """Select only the current image; clear any multi-selection."""
        if self.file_store is None:
            return
        if refresh_from_idx is not None and refresh_from_idx != current_idx:
            self.refresh_file_list_indices([refresh_from_idx])
        self._file_list_updating = True
        try:
            sel = self.file_tree.get_selection() if self.file_tree else None
            if sel is None:
                return
            # Drop Ctrl/Shift multi-select when navigating to another image.
            sel.unselect_all()
            if current_idx is None or current_idx < 0:
                return
            it = self._file_list_iter_for_index(current_idx)
            if it is None:
                return
            path = self.file_store.get_path(it)
            sel.select_path(path)
            self.file_tree.scroll_to_cell(path, None, False, 0.0, 0.0)
        finally:
            self._file_list_updating = False

    def update_file_list(self, current_idx=None):
        """Full rebuild + selection (only when the opened-names set changes)."""
        self.rebuild_file_list(current_idx)

    def on_file_list_query_tooltip(self, tree, x, y, keyboard_mode, tooltip):
        ok, tx, ty, model, path, it = tree.get_tooltip_context(
            x, y, keyboard_mode)
        if not ok or it is None:
            return False
        idx = model[it][2]
        if idx < 0 or idx >= len(self.names):
            return False
        path_name = self.names[idx]
        if idx in getattr(self, '_crop_saving', {}):
            tooltip.set_text(_("%s — saving crop/split…") % os.path.basename(path_name))
        elif idx in getattr(self, '_deskew_progress', set()):
            tooltip.set_text(_("%s — deskewing…") % os.path.basename(path_name))
        elif idx in getattr(self, '_rotate_progress', set()):
            tooltip.set_text(_("%s — rotating…") % os.path.basename(path_name))
        else:
            status = crop_output_status(path_name, bool(self.crop_subdir))
            tooltip.set_text(self._status_tooltip(path_name, status))
        tree.set_tooltip_row(tooltip, path)
        return True

    def refresh_file_list_status(self, idx=None):
        """Update crop/split icons. If idx is set, only that row; else all."""
        if self.file_store is None:
            return False
        if idx is not None:
            return self.refresh_file_list_indices([idx])
        crop_subdir = bool(self.crop_subdir)
        self._file_list_updating = True
        try:
            for row in self.file_store:
                i = row[2]
                if 0 <= i < len(self.names):
                    status = crop_output_status(self.names[i], crop_subdir)
                    row[0] = self._status_icon_name(status, self.names[i])
                    row[1] = os.path.basename(self.names[i])
        finally:
            self._file_list_updating = False
        self._redraw_file_list_names()
        return False  # for GLib.timeout_add one-shot

    def refresh_file_list(self, *_args):
        """Reload the list: drop missing files and refresh status icons."""
        old_names = list(getattr(self, 'names', []) or [])
        current_path = None
        cur = getattr(self, 'current_idx', -1)
        if 0 <= cur < len(old_names):
            current_path = old_names[cur]

        kept = []
        removed = 0
        for path in old_names:
            if os.path.isfile(path):
                kept.append(path)
            else:
                removed += 1
        self.names = kept

        new_idx = -1
        current_gone = False
        if current_path is not None:
            try:
                new_idx = self.names.index(current_path)
            except ValueError:
                current_gone = True
                if self.names:
                    new_idx = min(cur, len(self.names) - 1)
                else:
                    new_idx = -1

        self.rebuild_file_list(new_idx)

        if current_gone:
            if self.names and new_idx >= 0:
                self.drag.request_jump(new_idx)
            else:
                self.drag.escape()
            if removed:
                self.log(_("Removed %d missing file(s)") % removed)
        elif removed:
            self.log(_("Removed %d missing file(s); status updated") % removed)
        else:
            self.log(_("File list refreshed"))
        return False

    def schedule_file_list_status_refresh(self, idx=None):
        """Poll for async crop/split outputs a few times after save."""
        if idx is None:
            idx = getattr(self, 'current_idx', None)
        for delay in (400, 1200, 3000):
            GLib.timeout_add(
                delay, lambda i=idx: self.refresh_file_list_status(i))

    def _ensure_crop_progress_monitor(self):
        """Start periodic pie + title CPU/RAM updates while saves are pending."""
        if self._crop_monitor_id is not None:
            return
        system_cpu_percent()
        self._crop_monitor_id = GLib.timeout_add(
            250, self._on_crop_progress_tick)

    def _stop_crop_progress_monitor(self):
        mid = getattr(self, '_crop_monitor_id', None)
        if mid is not None:
            try:
                GLib.source_remove(mid)
            except Exception:
                pass
            self._crop_monitor_id = None
        self._crop_pending = 0
        self._crop_done = 0
        self._crop_total = 0
        self._crop_saving = {}
        self._crop_pies = {}
        self._title_resource_suffix = ""
        self._apply_window_title()

    def _on_crop_progress_tick(self):
        if getattr(self, '_crop_pending', 0) <= 0:
            self._crop_monitor_id = None
            return False
        self._update_crop_progress_ui()
        return True

    def _update_crop_progress_ui(self):
        """Update window-title CPU/RAM and per-file progress pies."""
        cpu = system_cpu_percent()
        ram = system_ram_percent()
        self._title_resource_suffix = _(
            "CPU %.0f%% … Memory %.0f%%") % (cpu, ram)
        self._apply_window_title()

        now = time.monotonic()
        for idx, info in list(getattr(self, '_crop_saving', {}).items()):
            estimate = float(info.get('estimate') or 8.0)
            elapsed = max(0.0, now - float(info.get('t0') or now))
            fraction = min(0.95, elapsed / estimate) if estimate > 0 else 0.5
            self._crop_pies[idx] = self._progress_pie_pixbuf(fraction)
            self._file_list_row_changed(idx)

    def queue_crop_save(self, request, list_idx):
        """Queue a crop/split in the background with a Files-list pie indicator.

        CPU/Memory usage is shown in the window title while jobs are pending.
        """
        if getattr(self, '_crop_pending', 0) <= 0:
            self._crop_pending = 0
            self._crop_done = 0
            self._crop_total = 0
            self._crop_saving = {}
            self._crop_pies = {}
        self._crop_pending += 1
        self._crop_total += 1
        self._crop_saving[list_idx] = {
            't0': time.monotonic(),
            'estimate': self._estimate_save_seconds(request.image_name),
        }
        self._crop_pies[list_idx] = self._progress_pie_pixbuf(0.02)
        self._file_list_row_changed(list_idx)
        self._ensure_crop_progress_monitor()
        self._update_crop_progress_ui()

        def on_done(ok):
            def finish():
                self._crop_pending = max(
                    0, getattr(self, '_crop_pending', 1) - 1)
                self._crop_done = getattr(self, '_crop_done', 0) + 1
                self._crop_saving.pop(list_idx, None)
                self._crop_pies.pop(list_idx, None)
                self.refresh_file_list_status(list_idx)
                if self._crop_pending <= 0:
                    self._stop_crop_progress_monitor()
                    if ok:
                        self.log(_("Crop save finished"))
                else:
                    self._update_crop_progress_ui()
                return False
            GLib.idle_add(finish)

        self.task.add(request._replace(on_done=on_done))

    def select_all_files(self):
        """Select all rows in the Files list without jumping the current image."""
        tree = getattr(self, 'file_tree', None)
        if tree is None or self.file_store is None:
            return False
        if len(self.file_store) == 0:
            return False
        sel = tree.get_selection()
        if sel is None:
            return False
        self._file_list_updating = True
        try:
            sel.select_all()
        finally:
            self._file_list_updating = False
        tree.grab_focus()
        self.log(_("Selected %d files") % len(self.file_store))
        return True

    def on_file_list_key_press(self, tree, event):
        """Ctrl+A selects every Files row when the list has focus."""
        ctrl = bool(event.state & gdk.ModifierType.CONTROL_MASK)
        if not (ctrl and event.keyval in (gdk.KEY_a, gdk.KEY_A)):
            return False
        return self.select_all_files()

    def on_file_list_selection_changed(self, selection):
        if self._file_list_updating:
            return
        model, paths = selection.get_selected_rows()
        if not paths:
            return
        # Jump only for a single selection (plain click). Ctrl/Shift multi-select
        # must not change the current image.
        if len(paths) != 1:
            return
        it = model.get_iter(paths[0])
        if it is None:
            return
        idx = model[it][2]
        self._jump_to_file_index(idx)

    def get_file_list_selected_indices(self):
        """Return sorted file indices currently selected in the Files list."""
        if self.file_tree is None or self.file_store is None:
            return []
        sel = self.file_tree.get_selection()
        if sel is None:
            return []
        _model, paths = sel.get_selected_rows()
        indices = []
        for path in paths:
            it = self.file_store.get_iter(path)
            if it is None:
                continue
            idx = self.file_store[it][2]
            if 0 <= idx < len(self.names):
                indices.append(idx)
        return sorted(set(indices))

    def rotate_selected(self, direction):
        """Rotate selected image(s) 90° on disk (original files, not out/)."""
        if direction not in ('ccw', 'cw'):
            return
        if getattr(self, '_batch_busy', False):
            self.log(_("A batch operation is already running"))
            return

        indices = self.get_file_list_selected_indices()
        current = getattr(self, 'current_idx', -1)

        # Single / none selected: rotate the selected row, else the current image.
        if len(indices) <= 1:
            if len(indices) == 1:
                idx_list = indices
            elif 0 <= current < len(self.names):
                idx_list = [current]
            else:
                return
            self._start_batch_rotate(idx_list, direction, current in idx_list)
            return

        n = len(indices)
        if direction == 'ccw':
            title = _("Rotate left?")
            primary = _("Rotate %d selected images 90° to the left?") % n
        else:
            title = _("Rotate right?")
            primary = _("Rotate %d selected images 90° to the right?") % n
        dialog = gtk.MessageDialog(
            transient_for=self['window1'],
            modal=True,
            destroy_with_parent=True,
            message_type=gtk.MessageType.QUESTION,
            buttons=gtk.ButtonsType.YES_NO,
            text=title,
        )
        dialog.format_secondary_text(
            primary + "\n\n"
            + _("This permanently modifies the image files on disk."))
        dialog.set_default_response(gtk.ResponseType.NO)
        response = dialog.run()
        dialog.destroy()
        if response != gtk.ResponseType.YES:
            return

        self._start_batch_rotate(indices, direction, current in indices)

    def _start_batch_rotate(self, indices, direction, reload_current):
        """Overwrite originals on disk; show per-row pies in the Files list."""
        items = [
            (i, self.names[i]) for i in indices if 0 <= i < len(self.names)]
        n = len(items)
        if n < 1:
            return

        self._batch_busy = True
        if not getattr(self, '_crop_pies', None):
            self._crop_pies = {}
        self._rotate_progress = {i for i, _ in items}
        for idx, _path in items:
            self._crop_pies[idx] = self._progress_pie_pixbuf(0.05)
            self._file_list_row_changed(idx)

        bar = getattr(self, 'batch_progress', None)
        if bar is not None:
            bar.set_fraction(0.0)
            bar.set_text(_("Rotating 0/%d…") % n)
            bar.show()
        self.log(_("Rotating 0/%d…") % n)

        def worker():
            errors = []
            for i, (idx, path) in enumerate(items):
                GLib.idle_add(self._on_batch_rotate_item_start, idx)
                err = rotate_image_file(path, direction)
                if err:
                    errors.append("%s: %s" % (os.path.basename(path), err))
                done = i + 1
                GLib.idle_add(
                    self._on_batch_rotate_item_done, idx, path, err, done, n)
            GLib.idle_add(
                self._on_batch_rotate_done, errors, n, reload_current)

        threading.Thread(target=worker, daemon=True).start()

    def _on_batch_rotate_item_start(self, idx):
        """Mark this Files row as the one currently rotating."""
        if not getattr(self, '_crop_pies', None):
            self._crop_pies = {}
        self._crop_pies[idx] = self._progress_pie_pixbuf(0.4)
        self._file_list_row_changed(idx)
        return False

    def _on_batch_rotate_item_done(self, idx, path, err, done, n):
        """Clear memory edit, fill the pie, then restore the normal status icon."""
        if path:
            self.clear_memory_edit(path)

        if not getattr(self, '_crop_pies', None):
            self._crop_pies = {}
        self._crop_pies[idx] = self._progress_pie_pixbuf(1.0)
        self._file_list_row_changed(idx)

        self._crop_pies.pop(idx, None)
        prog = getattr(self, '_rotate_progress', None)
        if prog is not None:
            prog.discard(idx)
        self.refresh_file_list_indices([idx])

        bar = getattr(self, 'batch_progress', None)
        if bar is not None:
            bar.set_fraction(done / float(max(n, 1)))
            bar.set_text(
                _("Rotating %d/%d: %s") % (done, n, os.path.basename(path)))
        self.log(_("Rotating %d/%d…") % (done, n))
        return False

    def _on_batch_rotate_done(self, errors, n, reload_current):
        self._batch_busy = False
        for idx in list(getattr(self, '_rotate_progress', set()) or []):
            if getattr(self, '_crop_pies', None):
                self._crop_pies.pop(idx, None)
            self.refresh_file_list_indices([idx])
        self._rotate_progress = set()

        bar = getattr(self, 'batch_progress', None)
        if bar is not None:
            bar.hide()
            bar.set_fraction(0.0)
            bar.set_text("")
        if errors:
            self.show_error(
                _("Some rotations failed:\n%s") % "\n".join(errors[:12]),
                title=_("Rotate error"))
        else:
            self.log(_("Rotated %d images") % n)
        if reload_current and getattr(self, 'current_idx', -1) >= 0:
            self.drag.request_jump(self.current_idx)
        else:
            self.refresh_file_list_status()
        return False

    def _jump_to_file_index(self, idx):
        if idx < 0 or idx >= len(self.names):
            return
        if idx == getattr(self, 'current_idx', -1):
            return
        self.drag.request_jump(idx)

    def on_file_list_button_press(self, tree, event):
        # Ensure Ctrl+A and other keys reach the list after clicking a row.
        if event.type == gdk.EventType.BUTTON_PRESS:
            tree.grab_focus()
        if event.type != gdk.EventType.BUTTON_PRESS or event.button != 3:
            return False
        hit = tree.get_path_at_pos(int(event.x), int(event.y))
        if hit is None:
            return False
        path = hit[0]
        sel = tree.get_selection()
        # Right-click on an unselected row: select only that row first.
        if sel is not None and not sel.path_is_selected(path):
            self._file_list_updating = True
            try:
                sel.unselect_all()
                sel.select_path(path)
            finally:
                self._file_list_updating = False
        it = self.file_store.get_iter(path)
        if it is None:
            return False
        idx = self.file_store[it][2]
        self.show_file_list_context_menu(event, idx)
        return True

    def show_file_list_context_menu(self, event, idx):
        if idx < 0 or idx >= len(self.names):
            return
        menu = gtk.Menu()
        outputs = existing_crop_outputs(
            self.names[idx], bool(self.crop_subdir))
        if outputs:
            label = (_("Show cropped images") if len(outputs) > 1
                     else _("Show cropped image"))
            item_show = gtk.MenuItem.new_with_label(label)
            item_show.connect(
                'activate', lambda *_a, i=idx: self.show_cropped_image(i))
            menu.append(item_show)
            menu.append(gtk.SeparatorMenuItem())
        item_reveal = gtk.MenuItem.new_with_label(
            _("See original in file-explorer"))
        item_reveal.connect(
            'activate', lambda *_a, i=idx: self.reveal_file_in_explorer(i))
        menu.append(item_reveal)
        item_reveal_crop = gtk.MenuItem.new_with_label(
            _("See cropped in file-explorer"))
        item_reveal_crop.set_sensitive(bool(outputs))
        item_reveal_crop.connect(
            'activate',
            lambda *_a, i=idx: self.reveal_cropped_in_explorer(i))
        menu.append(item_reveal_crop)
        item_delete = gtk.MenuItem.new_with_label(_("Move image to trash"))
        item_delete.connect(
            'activate', lambda *_a, i=idx: self.delete_file_from_disk(i))
        menu.append(item_delete)
        menu.show_all()
        menu.popup_at_pointer(event)

    def show_cropped_image(self, idx):
        """Open existing crop/split output(s) with the default viewer."""
        if idx < 0 or idx >= len(self.names):
            return
        outputs = existing_crop_outputs(
            self.names[idx], bool(self.crop_subdir))
        if not outputs:
            self.log(_("No cropped image found for %s")
                     % os.path.basename(self.names[idx]))
            return
        for path in outputs:
            uri = Gio.File.new_for_path(os.path.abspath(path)).get_uri()
            try:
                gtk.show_uri_on_window(
                    self['window1'], uri, gdk.CURRENT_TIME)
            except Exception as detail:
                self.log(_("Could not open %s: %s")
                         % (os.path.basename(path), detail))
                return

    def reveal_path_in_explorer(self, path):
        """Select path in the file manager, or open its folder as fallback."""
        path = os.path.abspath(path)
        if not os.path.exists(path):
            self.log(_("Not found: %s") % path)
            return
        uri = Gio.File.new_for_path(path).get_uri()
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            proxy = Gio.DBusProxy.new_sync(
                bus, Gio.DBusProxyFlags.NONE, None,
                'org.freedesktop.FileManager1',
                '/org/freedesktop/FileManager1',
                'org.freedesktop.FileManager1', None)
            proxy.call_sync(
                'ShowItems', GLib.Variant('(ass)', ([uri], '')),
                Gio.DBusCallFlags.NONE, -1, None)
            return
        except Exception:
            pass
        folder = os.path.dirname(path)
        try:
            folder_uri = Gio.File.new_for_path(folder).get_uri()
            gtk.show_uri_on_window(
                self['window1'], folder_uri, gdk.CURRENT_TIME)
        except Exception as detail:
            self.log(_("Could not open file explorer: %s") % detail)

    def reveal_file_in_explorer(self, idx):
        if idx < 0 or idx >= len(self.names):
            return
        self.reveal_path_in_explorer(self.names[idx])

    def reveal_cropped_in_explorer(self, idx):
        """Reveal crop/split output(s) for this file in the file manager."""
        if idx < 0 or idx >= len(self.names):
            return
        outputs = existing_crop_outputs(
            self.names[idx], bool(self.crop_subdir))
        if not outputs:
            self.log(_("No cropped image found for %s")
                     % os.path.basename(self.names[idx]))
            return
        # Show all outputs when possible (e.g. split -A/-B).
        uris = [
            Gio.File.new_for_path(os.path.abspath(p)).get_uri()
            for p in outputs if os.path.exists(p)
        ]
        if not uris:
            self.log(_("No cropped image found for %s")
                     % os.path.basename(self.names[idx]))
            return
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            proxy = Gio.DBusProxy.new_sync(
                bus, Gio.DBusProxyFlags.NONE, None,
                'org.freedesktop.FileManager1',
                '/org/freedesktop/FileManager1',
                'org.freedesktop.FileManager1', None)
            proxy.call_sync(
                'ShowItems', GLib.Variant('(ass)', (uris, '')),
                Gio.DBusCallFlags.NONE, -1, None)
            return
        except Exception:
            pass
        self.reveal_path_in_explorer(outputs[0])

    def delete_file_from_disk(self, idx):
        if idx < 0 or idx >= len(self.names):
            return
        path = self.names[idx]
        base = os.path.basename(path)
        dialog = gtk.MessageDialog(
            transient_for=self['window1'],
            modal=True,
            destroy_with_parent=True,
            message_type=gtk.MessageType.WARNING,
            buttons=gtk.ButtonsType.YES_NO,
            text=_("Move image to trash?"),
        )
        dialog.format_secondary_text(
            _("Move to trash:\n%s") % path)
        dialog.set_default_response(gtk.ResponseType.NO)
        response = dialog.run()
        dialog.destroy()
        if response != gtk.ResponseType.YES:
            return
        try:
            Gio.File.new_for_path(os.path.abspath(path)).trash(None)
        except Exception as detail:
            err = gtk.MessageDialog(
                transient_for=self['window1'],
                modal=True,
                destroy_with_parent=True,
                message_type=gtk.MessageType.ERROR,
                buttons=gtk.ButtonsType.OK,
                text=_("Could not move %s to trash: %s") % (base, detail),
            )
            err.run()
            err.destroy()
            return

        was_current = (idx == getattr(self, 'current_idx', -1))
        self.clear_skipped(path)
        del self.names[idx]
        self.log(_("Moved to trash: %s") % base)

        if not self.names:
            self.rebuild_file_list(-1)
            if was_current:
                self.drag.escape()
            return

        if was_current:
            new_idx = min(idx, len(self.names) - 1)
            self.rebuild_file_list(new_idx)
            self.drag.request_jump(new_idx)
        elif idx < self.current_idx:
            # Same image shifted down one slot in the list.
            self.current_idx -= 1
            self.rebuild_file_list(self.current_idx)
        else:
            self.rebuild_file_list(self.current_idx)

    def _sync_split_fill_color_button(self):
        if not getattr(self, 'split_fill_color_btn', None):
            return
        color = (
            getattr(self.drag, 'split_fill_color_override', None)
            or self.settings.get(
                "split_fill_color", DEFAULT_SETTINGS["split_fill_color"])
        )
        rgba = gdk.RGBA()
        rgba.parse(color)
        self.split_fill_color_btn.handler_block_by_func(
            self.on_split_fill_color_set)
        try:
            self.split_fill_color_btn.set_rgba(rgba)
        finally:
            self.split_fill_color_btn.handler_unblock_by_func(
                self.on_split_fill_color_set)

    def preview_split_fill_color(self, rgb):
        """Live-update the fill colour button while eyedropping (no commit)."""
        if not getattr(self, 'split_fill_color_btn', None):
            return
        rgba = gdk.RGBA()
        rgba.red = rgb[0] / 255.0
        rgba.green = rgb[1] / 255.0
        rgba.blue = rgb[2] / 255.0
        rgba.alpha = 1.0
        self.split_fill_color_btn.handler_block_by_func(
            self.on_split_fill_color_set)
        try:
            self.split_fill_color_btn.set_rgba(rgba)
        finally:
            self.split_fill_color_btn.handler_unblock_by_func(
                self.on_split_fill_color_set)

    def update_split_fill_bar(self):
        """Show fill options when split or crop-frame needs fill (non-rect)."""
        bar = getattr(self, 'split_fill_bar', None)
        if bar is None:
            return
        if not self.statusbar_visible():
            bar.hide()
            details_row = getattr(self, 'details_row', None)
            if details_row is not None:
                details_row.hide()
            return
        drag = self.drag
        split_needs = (
            bool(drag.split_mode)
            and len(getattr(drag, 'split_points', ()) or ()) > 2
        )
        shape_needs = bool(
            getattr(drag, 'crop_shape_is_nonrect', lambda: False)())
        show = drag.image is not None and (split_needs or shape_needs)
        details_row = getattr(self, 'details_row', None)
        table = self['table1']
        if show:
            # Avoid feedback loops while syncing from settings/override.
            # Checkbox is inverted vs stored split_fill_missing (solid fill).
            transparent = not self.settings.get("split_fill_missing", True)
            self.split_fill_check.handler_block_by_func(
                self.on_split_fill_check_toggled)
            try:
                self.split_fill_check.set_active(transparent)
            finally:
                self.split_fill_check.handler_unblock_by_func(
                    self.on_split_fill_check_toggled)
            self._sync_split_fill_color_button()
            # Children stay invisible under no_show_all unless shown here.
            self.split_fill_check.show()
            self._update_split_fill_color_visibility(transparent)
            bar.show()
            if details_row is not None:
                details_row.show()
        else:
            bar.hide()
            if details_row is not None:
                if table is not None and table.get_visible():
                    details_row.show()
                else:
                    details_row.hide()

    def _update_split_fill_color_visibility(self, transparent):
        """Hide fill-colour controls while transparency mode is on."""
        label = getattr(self, 'split_fill_color_label', None)
        btn = getattr(self, 'split_fill_color_btn', None)
        if transparent:
            if label is not None:
                label.hide()
            if btn is not None:
                btn.hide()
        else:
            if label is not None:
                label.show()
            if btn is not None:
                btn.show()

    def on_split_fill_check_toggled(self, btn):
        # Checked = transparency PNG; stored flag is the opposite (solid fill).
        transparent = btn.get_active()
        self.settings["split_fill_missing"] = not transparent
        save_settings(self.settings)
        self._update_split_fill_color_visibility(transparent)

    def on_split_fill_color_set(self, btn):
        rgba = btn.get_rgba()
        self.settings["split_fill_color"] = format_hex_color(
            round(rgba.red * 255),
            round(rgba.green * 255),
            round(rgba.blue * 255),
        )
        # Prefer the chosen colour over any eyedropper override.
        self.drag.split_fill_color_override = None
        save_settings(self.settings)

    def setup_menu(self):
        """Connect menubar actions and attach icons before each item label."""
        icons = (
            ('menuitem_open_file', 'document-open'),
            ('menuitem_open_dir', 'folder-open'),
            ('menuitem_recents', 'document-open-recent'),
            ('menuitem_undo', 'edit-undo'),
            ('menuitem_redo', 'edit-redo'),
            ('menuitem_reset_crop', 'view-restore'),
            ('menuitem_crop', 'edit-cut'),
            ('menuitem_rotate_left', 'object-rotate-left'),
            ('menuitem_rotate_right', 'object-rotate-right'),
            ('menuitem_preferences', 'preferences-system'),
            ('menuitem_zoom_in', 'zoom-in'),
            ('menuitem_zoom_out', 'zoom-out'),
            ('menuitem_about', 'help-about'),
            ('menuitem_contribute', 'emblem-shared'),
        )
        for name, icon_name in icons:
            item = self[name]
            if item is None:
                continue
            label = item.get_label() or ""
            old = item.get_child()
            if old is not None:
                item.remove(old)
            box = gtk.Box(orientation=gtk.Orientation.HORIZONTAL, spacing=6)
            img = gtk.Image.new_from_icon_name(icon_name, gtk.IconSize.MENU)
            box.pack_start(img, False, False, 0)
            lbl = gtk.AccelLabel(label=label)
            lbl.set_use_underline(True)
            lbl.set_xalign(0.0)
            lbl.set_accel_widget(item)
            box.pack_start(lbl, True, True, 0)
            item.add(box)
            box.show_all()

        # Show Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z next to history actions.
        for name, accel in (
            ('menuitem_undo', '<Primary>z'),
            ('menuitem_redo', '<Primary>y'),
            ('menuitem_reset_crop', '<Primary><Shift>z'),
        ):
            item = self[name]
            if item is None:
                continue
            child = item.get_child()
            if isinstance(child, gtk.Box):
                for w in child.get_children():
                    if isinstance(w, gtk.AccelLabel):
                        w.set_accel(
                            *gtk.accelerator_parse(accel)[:2])

        connections = (
            ('menuitem_open_file', self.drag.request_open),
            ('menuitem_open_dir', self.drag.request_open_dir),
            ('menuitem_undo', self.drag.undo),
            ('menuitem_redo', self.drag.redo),
            ('menuitem_reset_crop',
             lambda *a: self._on_reset_crop_area()),
            ('menuitem_crop', self.drag.done),
            ('menuitem_rotate_left', lambda *a: self.rotate_selected('ccw')),
            ('menuitem_rotate_right', lambda *a: self.rotate_selected('cw')),
            ('menuitem_preferences', self.show_settings),
            ('menuitem_zoom_in', lambda *a: self.drag.zoom("in")),
            ('menuitem_zoom_out', lambda *a: self.drag.zoom("out")),
            ('menuitem_about', self.show_about),
            ('menuitem_contribute', self.open_contribute),
        )
        for name, handler in connections:
            item = self[name]
            if item is not None:
                item.connect('activate', handler)
        self.update_history_menu()

    def _on_reset_crop_area(self, *_args):
        if self.drag.restore_prev_image_crop():
            self.log(_("Crop area reset to previous"))
        else:
            self.log(_("No previous crop area to restore"))

    def update_history_menu(self):
        drag = getattr(self, 'drag', None)
        if drag is None:
            return
        undo = self['menuitem_undo']
        redo = self['menuitem_redo']
        reset = self['menuitem_reset_crop']
        if undo is not None:
            undo.set_sensitive(drag.can_undo())
        if redo is not None:
            redo.set_sensitive(drag.can_redo())
        if reset is not None:
            reset.set_sensitive(drag.can_restore_prev_image_crop())

    def _set_menu_item_label(self, item, text):
        """Update label text for a menu item that has an icon+label box."""
        if item is None:
            return
        child = item.get_child()
        if isinstance(child, gtk.Box):
            for w in child.get_children():
                if isinstance(w, gtk.Label):
                    w.set_text(text)
                    w.set_use_underline(True)
                    return
        item.set_label(text)

    def choose_files(self):
        if self.filechooser is None:
            self.filechooser = filechooser.Chooser(
                _("Select images to crop"), self['window1'])
        files = self.filechooser.run(self.last_dir)
        if files:
            self.last_dir = os.path.dirname(files[0])
            for path in files:
                add_recent(self.settings, path)
            self.update_recents_menu()
        return list(files) if files else []

    IMAGE_EXTENSIONS = (
        '.jpg', '.jpeg', '.png', '.tif', '.tiff', '.gif',
        '.JPG', '.JPEG', '.PNG', '.TIF', '.TIFF', '.GIF',
    )

    def choose_directory(self):
        if self.folderchooser is None:
            self.folderchooser = filechooser.FolderChooser(
                _("Select directory to crop"), self['window1'])
        folder = self.folderchooser.run(self.last_dir)
        if not folder:
            return []
        self.last_dir = folder
        names = self.images_in_directory(folder)
        if names:
            add_recent(self.settings, folder)
            self.update_recents_menu()
        return names

    def images_in_directory(self, folder):
        names = []
        try:
            entries = sorted(os.listdir(folder))
        except OSError as detail:
            self.log(_("Could not read directory: %s") % detail)
            return []
        for name in entries:
            path = os.path.join(folder, name)
            if os.path.isfile(path) and name.endswith(self.IMAGE_EXTENSIONS):
                names.append(path)
        if not names:
            self.log(_("No images found in %s") % folder)
        return names

    def open_recent_path(self, path):
        """Resolve a recent file or folder into a list of image paths."""
        if not path:
            return []
        path = os.path.abspath(os.path.expanduser(path))
        if os.path.isdir(path):
            names = self.images_in_directory(path)
            if names:
                self.last_dir = path
                add_recent(self.settings, path)
                self.update_recents_menu()
            return names
        if os.path.isfile(path):
            self.last_dir = os.path.dirname(path)
            add_recent(self.settings, path)
            self.update_recents_menu()
            return [path]
        self.log(_("Not found: %s") % path)
        remove_recent(self.settings, path)
        self.update_recents_menu()
        return []

    def update_recents_menu(self):
        """Rebuild File → Recents... submenu from saved paths."""
        menu = self['menu_recents']
        parent = self['menuitem_recents']
        if menu is None:
            return
        for child in list(menu.get_children()):
            menu.remove(child)
        recents = list(self.settings.get("recents") or [])[:RECENT_MAX]
        if not recents:
            empty = gtk.MenuItem.new_with_label(_("No recent items"))
            empty.set_sensitive(False)
            menu.append(empty)
            empty.show()
            if parent is not None:
                parent.set_sensitive(True)
            return
        for path in recents:
            label = path
            home = os.path.expanduser("~")
            if path.startswith(home + os.sep):
                label = "~" + path[len(home):]
            item = gtk.MenuItem.new_with_label(label)
            item.connect(
                'activate',
                lambda _w, p=path: self.drag.request_open_recent(p))
            menu.append(item)
            item.show()
        if parent is not None:
            parent.set_sensitive(True)

    def show_idle(self):
        self.drag.image = None
        prev = self.current_idx
        self.current_idx = -1
        self._title_base = _("Tranchilo")
        self._apply_window_title()
        self.log(_("Open a file to start cropping"))
        self.update_nav_buttons(0, 0)
        self.update_zoom_buttons()
        self.sync_file_list_selection(-1, refresh_from_idx=prev)

    def set_image_title(self, image_name, index, total):
        base = os.path.basename(image_name)
        if total > 1:
            self._title_base = _(
                "Tranchilo - %s (%d/%d)") % (base, index + 1, total)
        else:
            self._title_base = _("Tranchilo - %s") % base
        self._apply_window_title()

    def _apply_window_title(self):
        """Set the window title, appending CPU/Memory while saves are pending."""
        base = getattr(self, '_title_base', None) or _("Tranchilo")
        suffix = getattr(self, '_title_resource_suffix', "") or ""
        w = self['window1']
        if w is None:
            return
        if suffix:
            w.set_title("%s  %s" % (base, suffix))
        else:
            w.set_title(base)

    def update_nav_buttons(self, index, total):
        prev_btn = self['toolbutton_prev']
        next_btn = self['toolbutton2']
        if prev_btn is not None:
            prev_btn.set_sensitive(total > 0 and index > 0)
        if next_btn is not None:
            next_btn.set_sensitive(total > 0 and index < total - 1)

    def get_image_viewport_size(self):
        """Pixel size of the image ScrolledWindow (fallback: screen estimate)."""
        # Let maximize / paned finish allocating before we measure.
        while gtk.events_pending():
            gtk.main_iteration_do(False)
        scroll = self['scrolledwindow1']
        if scroll is not None:
            alloc = scroll.get_allocation()
            w, h = int(alloc.width), int(alloc.height)
            if w >= 64 and h >= 64:
                return max(64, w - 4), max(64, h - 4)
        return int(max_w), int(max_h)

    def default_height_zoom_percent(self, image_w, image_h):
        """Zoom % so the image height fills the visible viewport height."""
        vw, vh = self.get_image_viewport_size()
        return fit_zoom_percent_to_height(image_w, image_h, vh, vw)

    def update_zoom_buttons(self):
        drag = self.drag
        menu_zoom_in = self['menuitem_zoom_in']
        menu_zoom_out = self['menuitem_zoom_out']
        label = getattr(self, 'zoom_label', None)
        minus = getattr(self, 'zoom_minus_btn', None)
        plus = getattr(self, 'zoom_plus_btn', None)
        has_image = drag.image is not None
        pct = getattr(drag, 'zoom_percent', None)
        if pct is None:
            pct = zoom_percent_from_scale(getattr(drag, 'scale', 1) or 1)
        can_zoom_in = has_image and pct < ZOOM_MAX_PERCENT
        can_zoom_out = has_image and pct > ZOOM_MIN_PERCENT
        if menu_zoom_in is not None:
            menu_zoom_in.set_sensitive(can_zoom_in)
        if menu_zoom_out is not None:
            menu_zoom_out.set_sensitive(can_zoom_out)
        if label is not None:
            if has_image:
                label.set_text(_("Zoom %d %%") % int(pct))
            else:
                label.set_text(_("Zoom — %"))
        if minus is not None:
            minus.set_sensitive(can_zoom_out)
        if plus is not None:
            plus.set_sensitive(can_zoom_in)

    def _app_version(self):
        app_dir = os.path.dirname(os.path.abspath(__file__))
        try:
            return subprocess.check_output(
                ['git', 'describe', '--tags', '--always'],
                cwd=app_dir, stderr=subprocess.DEVNULL, text=True,
            ).strip().lstrip('v')
        except (OSError, subprocess.CalledProcessError):
            pass
        changelog = os.path.join(app_dir, 'debian', 'changelog')
        try:
            with open(changelog, 'r', encoding='utf-8') as f:
                line = f.readline()
            # Format: package (version) ...
            start = line.find('(')
            end = line.find(')', start + 1)
            if start >= 0 and end > start:
                return line[start + 1:end]
        except OSError:
            pass
        return "unknown"

    def _last_mod_date(self):
        app_dir = os.path.dirname(os.path.abspath(__file__))
        try:
            return subprocess.check_output(
                ['git', 'log', '-1', '--format=%ad', '--date=short'],
                cwd=app_dir, stderr=subprocess.DEVNULL, text=True,
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            pass
        try:
            ts = os.path.getmtime(os.path.abspath(__file__))
            return datetime.date.fromtimestamp(ts).isoformat()
        except OSError:
            return "unknown"

    def show_about(self, *args):
        dialog = gtk.AboutDialog(transient_for=self['window1'], modal=True)
        dialog.set_program_name(APP_NAME)
        dialog.set_version(self._app_version())
        dialog.set_comments(
            _("Lossless JPEG cropping front-end\n"
              "Last modified: %s") % self._last_mod_date()
        )
        dialog.set_website(APP_FORGE_URL)
        dialog.set_website_label(APP_FORGE_URL)
        dialog.set_authors(APP_AUTHORS)
        dialog.add_credit_section(_("Contributors"), APP_CONTRIBUTORS)
        dialog.set_license_type(gtk.License.GPL_2_0)
        logo = app_logo_path()
        if logo:
            dialog.set_logo(GdkPixbuf.Pixbuf.new_from_file(logo))
        dialog.run()
        dialog.destroy()

    def open_contribute(self, *args):
        webbrowser.open(APP_FORGE_URL)

    def show_settings(self, *args):
        dialog = gtk.Dialog(
            title=_("Settings"),
            transient_for=self['window1'],
            modal=True,
            destroy_with_parent=True,
        )
        dialog.add_button(_("_Cancel"), gtk.ResponseType.CANCEL)
        dialog.add_button(_("_OK"), gtk.ResponseType.OK)
        dialog.set_default_response(gtk.ResponseType.OK)

        box = dialog.get_content_area()
        box.set_spacing(8)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.set_margin_top(12)
        box.set_margin_bottom(12)

        crop_check = gtk.CheckButton.new_with_label(
            _("Save crops in a 'crop' subdirectory (keep original filename)")
        )
        crop_check.set_active(self.settings.get("crop_subdir", False))
        box.pack_start(crop_check, False, False, 0)

        resume_check = gtk.CheckButton.new_with_label(
            _("When opening a list, ask to resume after the last cropped/split file")
        )
        resume_check.set_active(self.settings.get("ask_resume_last", True))
        box.pack_start(resume_check, False, False, 0)

        compress_box = gtk.Box(orientation=gtk.Orientation.HORIZONTAL, spacing=8)
        compress_label = gtk.Label(label=_("Compression (TIFF and other non-JPEG):"))
        compress_label.set_xalign(0)
        compress_combo = gtk.ComboBoxText()
        mode_ids = [m for m, _ in COMPRESS_MODES]
        for mode, label in COMPRESS_MODES:
            compress_combo.append(mode, _(label))
        current = self.settings.get("compress", "preserve")
        if current in mode_ids:
            compress_combo.set_active_id(current)
        else:
            compress_combo.set_active_id("preserve")
        compress_box.pack_start(compress_label, False, False, 0)
        compress_box.pack_start(compress_combo, True, True, 0)
        box.pack_start(compress_box, False, False, 0)

        hint = gtk.Label(
            label=_("JPEG files still use lossless jpegtran. "
                    "'Preserve source' keeps the original TIFF compression.")
        )
        hint.set_line_wrap(True)
        hint.set_xalign(0)
        hint.get_style_context().add_class("dim-label")
        box.pack_start(hint, False, False, 0)

        split_sep = gtk.Separator(orientation=gtk.Orientation.HORIZONTAL)
        box.pack_start(split_sep, False, False, 4)

        fill_check = gtk.CheckButton.new_with_label(
            _("Fill with transparency (PNG)")
        )
        # Inverted vs stored split_fill_missing (True = solid colour fill).
        fill_check.set_active(not self.settings.get("split_fill_missing", True))
        box.pack_start(fill_check, False, False, 0)

        color_box = gtk.Box(orientation=gtk.Orientation.HORIZONTAL, spacing=8)
        color_label = gtk.Label(label=_("Split fill color (non-vertical):"))
        color_label.set_xalign(0)
        color_btn = gtk.ColorButton()
        rgba = gdk.RGBA()
        rgba.parse(self.settings.get(
            "split_fill_color", DEFAULT_SETTINGS["split_fill_color"]))
        color_btn.set_rgba(rgba)
        color_btn.set_title(_("Split fill color"))
        color_box.pack_start(color_label, False, False, 0)
        color_box.pack_start(color_btn, False, False, 0)
        box.pack_start(color_box, False, False, 0)

        def on_fill_check_toggled(btn):
            color_box.set_sensitive(not btn.get_active())
            color_box.set_visible(not btn.get_active())

        fill_check.connect("toggled", on_fill_check_toggled)
        on_fill_check_toggled(fill_check)

        split_hint = gtk.Label(
            label=_("When enabled, missing areas stay transparent (PNG). "
                    "When disabled, they are filled with the colour below "
                    "so each half stays rectangular.")
        )
        split_hint.set_line_wrap(True)
        split_hint.set_xalign(0)
        split_hint.get_style_context().add_class("dim-label")
        box.pack_start(split_hint, False, False, 0)

        guide_sep = gtk.Separator(orientation=gtk.Orientation.HORIZONTAL)
        box.pack_start(guide_sep, False, False, 4)

        guide_color_box = gtk.Box(
            orientation=gtk.Orientation.HORIZONTAL, spacing=8)
        guide_color_label = gtk.Label(label=_("Crop / split guide color:"))
        guide_color_label.set_xalign(0)
        guide_color_btn = gtk.ColorButton()
        guide_rgba = gdk.RGBA()
        guide_rgba.parse(self.settings.get(
            "guide_color", DEFAULT_SETTINGS["guide_color"]))
        guide_color_btn.set_rgba(guide_rgba)
        guide_color_btn.set_title(_("Crop / split guide color"))
        guide_color_box.pack_start(guide_color_label, False, False, 0)
        guide_color_box.pack_start(guide_color_btn, False, False, 0)
        box.pack_start(guide_color_box, False, False, 0)

        dialog.show_all()
        on_fill_check_toggled(fill_check)
        response = dialog.run()
        if response == gtk.ResponseType.OK:
            self.settings["crop_subdir"] = crop_check.get_active()
            self.settings["ask_resume_last"] = resume_check.get_active()
            active = compress_combo.get_active_id() or "preserve"
            self.settings["compress"] = active
            # Checked = transparency → split_fill_missing False (no solid fill).
            self.settings["split_fill_missing"] = not fill_check.get_active()
            rgba = color_btn.get_rgba()
            self.settings["split_fill_color"] = format_hex_color(
                round(rgba.red * 255),
                round(rgba.green * 255),
                round(rgba.blue * 255),
            )
            guide_rgba = guide_color_btn.get_rgba()
            self.settings["guide_color"] = format_hex_color(
                round(guide_rgba.red * 255),
                round(guide_rgba.green * 255),
                round(guide_rgba.blue * 255),
            )
            self.crop_subdir = self.settings["crop_subdir"]
            self.task.compress_mode = self.settings["compress"]
            save_settings(self.settings)
            self.update_split_fill_bar()
            self.refresh_file_list_status()
            if getattr(self, 'drag', None) is not None and self.drag.image is not None:
                self.drag.render()
            self.log(_("Settings saved"))
        dialog.destroy()

    def maybe_resume_after_last(self, names, default_idx=0):
        """If enabled, ask to open at last-changed output index + 1.

        Returns default_idx when the setting is off, nothing to resume, or
        the user declines.
        """
        if not self.settings.get("ask_resume_last", True):
            return default_idx
        if not names or default_idx >= len(names):
            return default_idx
        last = last_changed_image_index(names, bool(self.crop_subdir))
        if last is None:
            return default_idx
        nxt = last + 1
        if nxt >= len(names):
            return default_idx
        last_name = os.path.basename(names[last])
        next_name = os.path.basename(names[nxt])
        dialog = gtk.MessageDialog(
            transient_for=self['window1'],
            modal=True,
            destroy_with_parent=True,
            message_type=gtk.MessageType.QUESTION,
            buttons=gtk.ButtonsType.YES_NO,
            text=_("Resume after the last modified crop/split?"),
        )
        dialog.format_secondary_text(
            _("Last processed: %s\nOpen next: %s (%d/%d)")
            % (last_name, next_name, nxt + 1, len(names))
        )
        dialog.set_default_response(gtk.ResponseType.YES)
        response = dialog.run()
        dialog.destroy()
        if response == gtk.ResponseType.YES:
            return nxt
        return default_idx

    def split_is_vertical(self, split_points, corners):
        """True if the split polyline is effectively a vertical cut."""
        _t, l, r, _b = corners
        width = max(r - l, 1)
        xs = [clamp(float(x), 0.0, 1.0) * width for x, _y in split_points]
        return max(xs) - min(xs) <= 1.0

    def resolve_split_fill(self, do_split, split_points, corners,
                           crop_shape_points=None):
        """Return (split_fill, split_fill_color) for a CropRequest."""
        color = getattr(self.drag, 'split_fill_color_override', None) or self.settings.get(
            "split_fill_color", DEFAULT_SETTINGS["split_fill_color"])
        needs_fill = False
        if crop_shape_points and not crop_shape_is_rectangular(crop_shape_points):
            needs_fill = True
        if do_split and not self.split_is_vertical(split_points, corners):
            needs_fill = True
        if not needs_fill:
            return True, color
        return bool(self.settings.get("split_fill_missing", True)), color

    def log(self, msg):
        s = self['statusbar1']
        if s:
            s.pop(0)
            s.push(0, msg)
    progress = log

    def show_error(self, message, title=None):
        """Show an error dialog on the GTK main thread (safe from workers)."""
        if title is None:
            title = _("Save error")

        def _show():
            dialog = gtk.MessageDialog(
                transient_for=self['window1'],
                modal=True,
                destroy_with_parent=True,
                message_type=gtk.MessageType.ERROR,
                buttons=gtk.ButtonsType.OK,
                text=title,
            )
            dialog.format_secondary_text(str(message))
            dialog.run()
            dialog.destroy()
            return False

        GLib.idle_add(_show)

    def set_busy(self, is_busy=True):
        self.drag.busy = is_busy
        i = self['image1']
        if not i:
            return
        # Always refresh the cursor; when no image is loaded, idle_motion
        # clears a leftover watch/busy cursor from the last crop.
        pointer = get_pointer(i)
        if pointer is not None:
            self.drag.idle_motion(pointer.x, pointer.y)
        elif self.drag.image is None:
            win = i.get_window() if hasattr(i, 'get_window') else None
            if win is not None:
                win.set_cursor(None)

    def play_cant_continue_sound(self):
        """System bell: no next image after the last Files item."""
        display = gdk.Display.get_default()
        if display is not None:
            display.beep()

    def run(self):
        drag = self.drag
        prev_name = None
        cropped_any_image = False
        self.names = list(self.files) if self.files else []
        idx = 0
        cli_files = bool(self.files)
        if self.names:
            idx = self.maybe_resume_after_last(self.names, 0)
        self.update_file_list(-1)

        while True:
            if idx < 0:
                idx = 0

            if idx >= len(self.names):
                self.show_idle()
                self.set_busy(0)
                v = self.drag.wait()
                # Stay idle: do not leave the watch cursor spinning.
                self.set_busy(0)
                if v == -1:
                    break
                if v in (0, 1, 2):
                    # Crop / next / save-and-stay with nothing left to open.
                    self.play_cant_continue_sound()
                    self.log(_("No more files"))
                    continue
                if v == 4:
                    new_files = self.choose_files()
                    if new_files:
                        self.clear_skipped()
                        self.names = list(new_files)
                        idx = 0
                        self.update_file_list(idx)
                    continue
                if v == 5:
                    new_files = self.choose_directory()
                    if new_files:
                        self.clear_skipped()
                        self.names = list(new_files)
                        idx = 0
                        self.update_file_list(idx)
                    continue
                if v == 6:
                    path = self.pending_recent
                    self.pending_recent = None
                    new_files = self.open_recent_path(path)
                    if new_files:
                        self.clear_skipped()
                        self.names = list(new_files)
                        idx = 0
                        self.update_file_list(idx)
                    continue
                if v == 7:
                    jump = self.pending_jump
                    self.pending_jump = None
                    if jump is not None and 0 <= jump < len(self.names):
                        idx = jump
                    continue
                continue

            image_name = self.names[idx]
            prev_idx = self.current_idx
            self.current_idx = idx
            drag.save_prev_crop()
            drag.round_right_and_bottom = self.round_right_and_bottom
            self.set_image_title(image_name, idx, len(self.names))
            self.update_nav_buttons(idx, len(self.names))
            self.sync_file_list_selection(idx, refresh_from_idx=prev_idx)
            self.set_busy()
            try:
                cached = self.get_memory_edit(image_name)
                if cached is not None:
                    image = self._copy_pil_with_meta(cached)
                    drag.copy_of_original = image.copy()
                    self.working_image = image
                    self.memory_image_dirty = True
                else:
                    image = Image.open(image_name)
                    drag.copy_of_original = image.copy()   # Needed by zoom()
                    self.working_image = image
                    self.memory_image_dirty = False
                if getattr(drag, 'deskew_mode', False):
                    self.set_deskew_mode(False)
                drag.round_x, drag.round_y = image_round(image)
                drag.w, drag.h = image.size
                # Default: fill the visible viewport height with the full image height.
                pct = self.default_height_zoom_percent(drag.w, drag.h)
                fit_pct = ZOOM_MIN_PERCENT
                fit_scale = scale_from_zoom_percent(fit_pct)
                scale = scale_from_zoom_percent(pct)
                thumbnail = make_zoom_thumbnail(image, pct)
            except (IOError,) as detail:
                m = gtk.MessageDialog(
                    transient_for=self['window1'],
                    modal=True,
                    destroy_with_parent=True,
                    message_type=gtk.MessageType.ERROR,
                    buttons=gtk.ButtonsType.OK,
                    text="Could not open %s: %s" % (image_name, detail),
                )
                m.show()
                m.run()
                m.destroy()
                idx += 1
                continue
            image_type = image.format.lower() if image.format else "png"
            drag.image = thumbnail
            drag.rotation = 1
            rotation = image_rotation(image)
            drag.original_rotation = rotation   # Needed by zoom()
            if rotation in (3,6,8):
                while drag.rotation != rotation:
                    drag.rotate_ccw()
            # Carry last crop into this image. Ctrl+Shift+Z walks older
            # distinct saved crop regions one step at a time.
            drag.restore_prev_crop()
            drag.set_crop_baseline()
            drag.clear_history()
            drag.fit_scale = fit_scale
            drag.fit_zoom_percent = fit_pct
            drag.zoom_percent = pct
            drag.scale = scale
            self.update_zoom_buttons()
            self.update_history_menu()

            v = 2
            while v == 2:
                self.set_busy(0)
                v = self.drag.wait()
                self.set_busy()
                if v == -1: break      # user closed app
                if v == 3:             # previous image
                    break
                if v == 7:             # jump to file from side list
                    jump = self.pending_jump
                    if (jump is not None and jump > idx
                            and crop_output_status(
                                image_name, bool(self.crop_subdir))
                            not in ("crop", "split")):
                        self.mark_skipped(image_name, idx)
                    break
                if v == 4:             # open files (replace Files list)
                    new_files = self.choose_files()
                    if new_files:
                        self.clear_skipped()
                        self.names = list(new_files)
                        idx = 0
                        self.update_file_list(idx)
                        break              # reload first of new selection
                    v = 2
                    continue
                if v == 5:             # open directory
                    new_files = self.choose_directory()
                    if new_files:
                        self.clear_skipped()
                        self.names = list(new_files)
                        idx = 0
                        self.update_file_list(idx)
                        break              # reload first file of new dir
                    v = 2
                    continue
                if v == 6:             # open recent file/folder (replace Files list)
                    path = self.pending_recent
                    self.pending_recent = None
                    new_files = self.open_recent_path(path)
                    if new_files:
                        self.clear_skipped()
                        self.names = list(new_files)
                        idx = 0
                        self.update_file_list(idx)
                        break              # reload first of new selection
                    v = 2
                    continue
                if v == 0:
                    self.log("Skipped %s" % os.path.basename(image_name))
                    self.mark_skipped(image_name, idx)
                    break              # user hit "next" / escape / right
                if v == 2: # save but stick with this image
                    target = self.output_name(image_name,image_type,True,prev_name)
                    prev_name = target
                else:
                    target = self.output_name(image_name,image_type)
                if not target:
                    self.log("Skipped %s" % os.path.basename(image_name))
                    continue # user hit "cancel" on save dialog
                split_points = tuple(
                    (float(x), float(y)) for x, y in drag.split_points)
                crop_shape_points = tuple(
                    (float(x), float(y)) for x, y in drag.crop_shape_points)
                corners = drag.get_corners()
                do_split = bool(drag.split_mode)
                fill_choice = self.resolve_split_fill(
                    do_split, split_points, corners,
                    crop_shape_points=crop_shape_points)
                split_fill, split_fill_color = fill_choice
                try:
                    needed = estimate_save_bytes(
                        image_name, image, target, do_split=do_split)
                    require_disk_space(target, needed)
                except (OSError, IOError) as detail:
                    self.show_error(
                        _("Could not save %s:\n%s")
                        % (os.path.basename(target), detail),
                        title=_("Save error"))
                    continue
                save_image = self.working_image if self.working_image is not None else image
                was_last = idx >= len(self.names) - 1
                self.queue_crop_save(
                    CropRequest(
                        image=save_image,
                        image_name=image_name,
                        corners=corners,
                        rotation=drag.rotation,
                        target=target,
                        split=do_split,
                        split_points=split_points,
                        split_fill=split_fill,
                        split_fill_color=split_fill_color,
                        save_from_memory=bool(self.memory_image_dirty),
                        crop_shape_points=crop_shape_points,
                    ),
                    idx,
                )
                # Crop consumes the in-memory deskew for this file.
                self.clear_memory_edit(image_name)
                self.clear_skipped(image_name)
                self.memory_image_dirty = False
                self.refresh_file_list_indices([idx])
                cropped_any_image = True
                if was_last and v == 1:
                    # Applied the last Files item: nowhere further to go.
                    self.play_cant_continue_sound()
                    self.log(_("Last file — nothing more below"))
            if v == -1: break # user closed app
            if v == 7:
                jump = self.pending_jump
                self.pending_jump = None
                if jump is not None and 0 <= jump < len(self.names):
                    idx = jump
                continue
            if v == 3:
                if idx > 0:
                    idx -= 1
                continue
            idx += 1
            # Next/skip on the last item (no crop): same end-of-list cue.
            if v == 0 and idx >= len(self.names):
                self.play_cant_continue_sound()
                self.log(_("No more files"))

        if cli_files and not cropped_any_image:
            raise SystemExit(1)

    def output_name(self, image_name, image_type, chooser=False, prev_name=None):
        image_name = os.path.abspath(image_name)
        i = os.path.basename(image_name)
        if chooser and prev_name is not None:
            d = os.path.dirname(prev_name)
            j = os.path.basename(prev_name)
        elif self.crop_subdir:
            d = os.path.join(os.path.dirname(image_name), "crop")
            j = i
            if os.access(os.path.dirname(image_name), os.W_OK) and not chooser:
                os.makedirs(d, exist_ok=True)
                return os.path.join(d, j)
        else:
            d = os.path.dirname(image_name)
            j = os.path.splitext(i)[0]
            if j.endswith('-crop'): j += os.path.splitext(i)[1]
            else: j += "-crop" + os.path.splitext(i)[1]
            if os.access(d, os.W_OK) and not chooser: return os.path.join(d, j)
        title = _('Save cropped version of %s') % i
        if self.dirchooser is None:
            self.dirchooser = filechooser.DirChooser(title, self['window1'])
        else:
            self.dirchooser.set_title(title)
        folder = d if os.access(d, os.W_OK) or (
            self.crop_subdir and os.access(os.path.dirname(image_name), os.W_OK)
        ) else desktop_name()
        if self.crop_subdir and folder == d:
            os.makedirs(d, exist_ok=True)
        self.dirchooser.set_current_folder(folder)
        self.dirchooser.set_current_name(j)
        r = self.dirchooser.run()
        if not r: return ''
        r = r[0]
        e = os.path.splitext(r)[1]
        if image_type == "jpeg":
            if e.lower() in ['.jpg', '.jpeg']: return r
            return e + ".jpg"
        elif e.lower() == "." + image_type: return r
        else: return e + "." + image_type

parser = argparse.ArgumentParser(description="Losslessly crop images")
parser.add_argument("-round-rb", default=False, action="store_true", dest="round_right_and_bottom", help="Round the right and bottom coordinates to MCU boundaries")
parser.add_argument("--crop-subdir", default=False, action="store_true",
                    help="Write crops into a 'crop' subdirectory, keeping the original filename")
parser.add_argument('files', metavar='FILE', nargs='*', type=str, help="Files to be cropped")
args = parser.parse_args()

app = App(
    round_right_and_bottom=args.round_right_and_bottom,
    crop_subdir=args.crop_subdir,
    files=args.files,
)

def _handle_sigint(*_args):
    """Quit cleanly on Ctrl+C from the terminal."""
    try:
        app.drag.close()
    except Exception:
        sys.exit(0)
    return GLib.SOURCE_CONTINUE

GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, _handle_sigint)

try:
    app.run()
except KeyboardInterrupt:
    pass
finally:
    app.task.done()
    del app.task
    del app.drag
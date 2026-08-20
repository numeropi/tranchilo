#!/usr/bin/python3
#    cropgui, a graphical front-end for lossless jpeg cropping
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
#import gtk.glade
from gi.repository import Gdk as gdk
import filechooser
from gi.repository import GdkPixbuf as GdkPixbuf

import argparse
import signal
import sys
import traceback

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
        g['toolbutton3'].connect('clicked', self.ccw)
        g['toolbutton4'].connect('clicked', self.cw)
        zoom_in_btn = g['toolbutton_zoom_in']
        if zoom_in_btn is not None:
            zoom_in_btn.connect('clicked', lambda *a: self.zoom("in"))
        zoom_out_btn = g['toolbutton_zoom_out']
        if zoom_out_btn is not None:
            zoom_out_btn.connect('clicked', lambda *a: self.zoom("out"))
        settings_btn = g['toolbutton_settings']
        if settings_btn is not None:
            settings_btn.connect('clicked', g.show_settings)
        i.connect('scroll-event', self.scroll_zoom)

    def ccw(self, event):
        self.rotate_ccw()
    def cw(self, event):
        self.rotate_cw()

    def coords(self, event):
        return event.x, event.y

    def press(self, w, event):
        if self.image is None:
            return
        if event.type == gdk.EventType._2BUTTON_PRESS:
            return self.done()
        x, y = self.coords(event)
        self.drag_start(x, y, event.state & gdk.ModifierType.SHIFT_MASK)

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
        DRAG_SPLIT_T: gdk.Cursor(gdk.CursorType.SB_H_DOUBLE_ARROW),
        DRAG_SPLIT_B: gdk.Cursor(gdk.CursorType.SB_H_DOUBLE_ARROW)}

    def idle_motion(self, x, y):
        i = self.g['image1']
        if not i or self.image is None:
            return
        if self.busy: cursor = self.idle_cursor
        else:
            what = self.classify(x, y)
            cursor = self.cursor_map.get(what, None)
#        i.window.set_cursor(cursor)

    def release(self, w, event):
        if self.image is None:
            return
        x, y = self.coords(event)
        self.drag_end(x, y)

    def done(self, *args):
        self.result = 1
        self.loop.quit()

    def on_split_toggled(self, btn):
        self.split_mode = btn.get_active()
        crop_btn = self.g['toolbutton1']
        if crop_btn is not None:
            crop_btn.set_label(_("Crop&Split") if self.split_mode else _("Crop"))
        if self.image is not None:
            self.render()

    def escape(self, *args):
        self.result = 0
        self.loop.quit()

    def save_and_stay(self, *args):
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

    def close(self, *args):
        self.result = -1
        loop = getattr(self, 'loop', None)
        if loop is not None and loop.is_running():
            loop.quit()

    # Zoom changes the display scale (power of 2). The image lives in a
    # ScrolledWindow so zooming in adds scrollbars instead of growing the window.
    def zoom(self, in_out):
        if self.image is None or not hasattr(self, 'copy_of_original'):
            return
        if in_out == "in":
            if self.scale <= 1:
                return
            new_scale = self.scale // 2
        else:
            fit = getattr(self, 'fit_scale', None) or self.scale
            new_scale = self.scale * 2
            if new_scale > fit:
                new_scale = fit
            if new_scale == self.scale:
                return

        # These values get reset below; save and restore them explicitly.
        t, l, r, b = self.top, self.left, self.right, self.bottom

        image = self.copy_of_original
        # Must reset .w and .h since those may have been "rotated".
        self.w, self.h = image.size
        thumbnail = image.copy()
        thumbnail.thumbnail((max(1, self.w // new_scale), max(1, self.h // new_scale)))
        self.image = thumbnail
        self.rotation = 1
        rotation = self.original_rotation
        if rotation in (3, 6, 8):
            while self.rotation != rotation:
                self.rotate_ccw()
        self.scale = new_scale
        self.set_crop(t, l, r, b)
        self.g.update_zoom_buttons()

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
        if self.image is None:
            if e.keyval == gdk.KEY_Escape: self.escape()
            elif e.keyval == gdk.KEY_q or e.string == 'q': self.close()
            elif ctrl and e.keyval in (gdk.KEY_o, gdk.KEY_O):
                self.request_open()
            elif ctrl and e.keyval in (gdk.KEY_d, gdk.KEY_D):
                self.request_open_dir()
            return True
        if e.keyval == gdk.KEY_Escape: self.escape()
        elif e.keyval == gdk.KEY_Return: self.done()
        elif e.keyval == gdk.KEY_Left:
            if self._nav_can_previous():
                self.previous()
        elif e.keyval == gdk.KEY_Right:
            if self._nav_can_next():
                self.escape()
        elif ctrl and e.keyval in (gdk.KEY_c, gdk.KEY_C): self.done()
        elif ctrl and e.keyval in (gdk.KEY_o, gdk.KEY_O):
            self.request_open()
        elif ctrl and e.keyval in (gdk.KEY_d, gdk.KEY_D):
            self.request_open_dir()
        elif ctrl and e.keyval in (gdk.KEY_plus, gdk.KEY_equal, gdk.KEY_KP_Add):
            self.zoom("in")
        elif ctrl and e.keyval in (gdk.KEY_minus, gdk.KEY_KP_Subtract):
            self.zoom("out")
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
            elif e.string in ',<': self.rotate_ccw()
            elif e.string in '.>': self.rotate_cw()
            elif e.string in 'h': self.set_crop(self.top, max(0, self.left - self.round_x), self.right, self.bottom)
            elif e.string in 'j': self.set_crop(min(self.h, self.top + self.round_y), self.left, self.right, self.bottom)
            elif e.string in 'k': self.set_crop(max(0, self.top - self.round_y), self.left, self.right, self.bottom)
            elif e.string in 'l': self.set_crop(self.top, min(self.h, self.left + self.round_x), self.right, self.bottom)
            elif e.string in 'H': self.set_crop(self.top, self.left, max(0, self.right - r_delta), self.bottom)
            elif e.string in 'J': self.set_crop(self.top, self.left, self.right, min(self.h, self.bottom + b_delta))
            elif e.string in 'K': self.set_crop(self.top, self.left, self.right, max(0, self.bottom - b_delta))
            elif e.string in 'L': self.set_crop(self.top, self.left, min(self.w, self.right + r_delta), self.bottom)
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

        if self.image is None:
            pixbuf = GdkPixbuf.Pixbuf.new_from_data('\0\0\0',
                GdkPixbuf.Colorspace.RGB, 0, 8, 1, 1, 3)
            i.set_from_pixbuf(pixbuf)
            g['pos_left'].set_text('---')
            g['pos_right'].set_text('---')
            g['pos_top'].set_text('---')
            g['pos_bottom'].set_text('---')
            g['pos_width'].set_text('---')
            g['pos_height'].set_text('---')
            g['pos_ratio'].set_text('---')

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
        self.task = CropTask(self)
        self.task.compress_mode = self.settings["compress"]
        self.dirchooser = None
        self.filechooser = None
        self.folderchooser = None
        self.last_dir = None
        self['window1'].set_title(_("CropGTK"))

    def __getitem__(self, name):
        return self.builder.get_object(name)

    def setup_open_control(self):
        """Single Open button + mode combo (Open File / Open Directory)."""
        button = self['button_open']
        combo = self['combobox_open_mode']
        if button is None or combo is None:
            return
        icon = gtk.Image.new_from_icon_name("document-open", gtk.IconSize.BUTTON)
        button.set_image(icon)
        button.set_always_show_image(True)
        # Avoid duplicating items if builder is reloaded.
        if combo.get_model() is None or len(combo.get_model()) == 0:
            combo.append_text(_("Open File"))
            combo.append_text(_("Open Directory"))
        combo.set_active(0)
        combo.connect("changed", self.on_open_mode_changed)
        self.on_open_mode_changed(combo)
        button.connect("clicked", self.on_open_clicked)

    def on_open_mode_changed(self, combo):
        icon_name = "folder-open" if combo.get_active() == 1 else "document-open"
        button = self['button_open']
        if button is not None:
            button.set_image(
                gtk.Image.new_from_icon_name(icon_name, gtk.IconSize.BUTTON))

    def on_open_clicked(self, *args):
        combo = self['combobox_open_mode']
        if combo is not None and combo.get_active() == 1:
            self.drag.request_open_dir()
        else:
            self.drag.request_open()

    def choose_files(self):
        if self.filechooser is None:
            self.filechooser = filechooser.Chooser(
                _("Select images to crop"), self['window1'])
        files = self.filechooser.run(self.last_dir)
        if files:
            self.last_dir = os.path.dirname(files[0])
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

    def show_idle(self):
        self.drag.image = None
        self['window1'].set_title(_("CropGTK"))
        self.log(_("Open a file to start cropping"))
        self.update_nav_buttons(0, 0)
        self.update_zoom_buttons()

    def set_image_title(self, image_name, index, total):
        base = os.path.basename(image_name)
        if total > 1:
            self['window1'].set_title(
                _("%s (%d/%d) - CropGTK") % (base, index + 1, total))
        else:
            self['window1'].set_title(_("%s - CropGTK") % base)

    def update_nav_buttons(self, index, total):
        prev_btn = self['toolbutton_prev']
        next_btn = self['toolbutton2']
        if prev_btn is not None:
            prev_btn.set_sensitive(total > 0 and index > 0)
        if next_btn is not None:
            next_btn.set_sensitive(total > 0 and index < total - 1)

    def update_zoom_buttons(self):
        drag = self.drag
        zoom_in = self['toolbutton_zoom_in']
        zoom_out = self['toolbutton_zoom_out']
        has_image = drag.image is not None
        scale = getattr(drag, 'scale', 1) or 1
        fit = getattr(drag, 'fit_scale', scale) or scale
        if zoom_in is not None:
            zoom_in.set_sensitive(has_image and scale > 1)
        if zoom_out is not None:
            zoom_out.set_sensitive(has_image and scale < fit)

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

        dialog.show_all()
        response = dialog.run()
        if response == gtk.ResponseType.OK:
            self.settings["crop_subdir"] = crop_check.get_active()
            active = compress_combo.get_active_id() or "preserve"
            self.settings["compress"] = active
            self.crop_subdir = self.settings["crop_subdir"]
            self.task.compress_mode = self.settings["compress"]
            save_settings(self.settings)
            self.log(_("Settings saved"))
        dialog.destroy()

    def log(self, msg):
        s = self['statusbar1']
        if s:
            s.pop(0)
            s.push(0, msg)
    progress = log

    def set_busy(self, is_busy=True):
        self.drag.busy = is_busy
        i = self['image1']
        if i:
            pointer = get_pointer(i)
            if pointer is not None:
                self.drag.idle_motion(pointer.x, pointer.y)

    def run(self):
        drag = self.drag
        task = self.task
        prev_name = None
        cropped_any_image = False
        names = list(self.files) if self.files else []
        idx = 0
        cli_files = bool(self.files)

        while True:
            if idx < 0:
                idx = 0

            if idx >= len(names):
                self.show_idle()
                self.set_busy(0)
                v = self.drag.wait()
                self.set_busy()
                if v == -1:
                    break
                if v == 4:
                    new_files = self.choose_files()
                    if new_files:
                        idx = len(names)
                        names.extend(new_files)
                    continue
                if v == 5:
                    new_files = self.choose_directory()
                    if new_files:
                        idx = len(names)
                        names.extend(new_files)
                    continue
                continue

            image_name = names[idx]
            drag.save_prev_crop()
            drag.round_right_and_bottom = self.round_right_and_bottom
            self.set_image_title(image_name, idx, len(names))
            self.update_nav_buttons(idx, len(names))
            self.set_busy()
            try:
                image = Image.open(image_name)
                drag.copy_of_original = image.copy()   # Needed by zoom()
                drag.round_x, drag.round_y = image_round(image)
                drag.w, drag.h = image.size
                scale = 1
                scale = max (scale, nextPowerOf2((drag.w-1)/(max_w+1)))
                scale = max (scale, nextPowerOf2((drag.h-1)/(max_h+1)))
                thumbnail = image.copy()
                thumbnail.thumbnail((drag.w//scale, drag.h//scale))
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
            drag.fit_scale = scale
            drag.scale = scale
            self.update_zoom_buttons()

            v = 2
            while v == 2:
                self.set_busy(0)
                v = self.drag.wait()
                self.set_busy()
                if v == -1: break      # user closed app
                if v == 3:             # previous image
                    break
                if v == 4:             # open more files
                    new_files = self.choose_files()
                    if new_files:
                        names[idx + 1:idx + 1] = new_files
                        self.set_image_title(image_name, idx, len(names))
                        self.update_nav_buttons(idx, len(names))
                    v = 2
                    continue
                if v == 5:             # open directory
                    new_files = self.choose_directory()
                    if new_files:
                        names[idx + 1:idx + 1] = new_files
                        self.set_image_title(image_name, idx, len(names))
                        self.update_nav_buttons(idx, len(names))
                    v = 2
                    continue
                if v == 0:
                    self.log("Skipped %s" % os.path.basename(image_name))
                    break              # user hit "next" / escape / right
                if v == 2: # save but stick with this image
                    target = self.output_name(image_name,image_type,True,prev_name)
                    prev_name = target
                else:
                    target = self.output_name(image_name,image_type)
                if not target:
                    self.log("Skipped %s" % os.path.basename(image_name))
                    continue # user hit "cancel" on save dialog
                task.add(CropRequest(
                    image=image,
                    image_name=image_name,
                    corners=drag.get_corners(),
                    rotation=drag.rotation,
                    target=target,
                    split=bool(drag.split_mode),
                    split_top=drag.split_top,
                    split_bottom=drag.split_bottom,
                ))
                cropped_any_image = True
            if v == -1: break # user closed app
            if v == 3:
                if idx > 0:
                    idx -= 1
                continue
            idx += 1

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
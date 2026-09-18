<p align="center">
  <img src="tranchilo.png" alt="Tranchilo logo" width="180">
</p>

# Tranchilo

**Tranchilo** is a fork of [cropgui](https://codeberg.org/jepler/cropgui) with new features for working with large scan folders (crop & split, Files sidebar with status icons, deskew, batch rotate, zoom in 10% steps, and more). The upstream project remains [cropgui on Codeberg](https://codeberg.org/jepler/cropgui); this fork is developed as **Tranchilo**.

A GTK (and Tk) GUI for **lossless JPEG cropping**, with optional **crop & split** for dividing an image along a custom line.

Of the pictures I'd like to put online, I've found that in 75% of the cases
where I want to retouch the photo, it's to crop it and nothing else. Since I
shoot in jpeg, it's a lossy process to load the jpeg in gimp, crop it, and
write the result.

It turns out that debian's jpegtran has a "-crop" flag which performs lossless
cropping of jpeg images as long as the crop is to a multiple of what the
manpage calls the "iMCU boundary", usually an 8x8 or 16x16 block of pixels.
This feature may have been pioneered by Guido of jpegclub.org some years ago.

There's apparently a nice Windows front-end to this program, but I didn't find
a Linux one. So I wrote one! It's pretty basic, but it gets the job done.

## Screenshots

Crop and split interface: yellow crop border, red split line with vertices
(drag the line horizontally, click or use the context menu to add points):

<img src="screenshots/split_interface.png" alt="Tranchilo split interface" width="60%">

After a split, two files are written (`*-A` and `*-B`). Non-vertical cuts can
fill missing areas so each half stays rectangular:

<img src="screenshots/after_split.png" alt="Split output A and B" width="60%">

The **Files** list on the right keeps track of large scan folders (hundreds or
thousands of pages). Click a filename to jump to that image. Status icons show
whether a crop (`*-crop` or a file under `crop/`) or a split (`*-A` / `*-B`)
already exists, so you can see at a glance which pages are done and which were
forgotten:

<img src="screenshots/file_list.png" alt="Files list with crop status icons" width="60%">

## Usage

To run Tranchilo, either list files on the commandline or select them from a file
browser (in the latter case, you're returned to the browser after cropping the
selected file(s); hit 'cancel' to exit completely). The output filename is
chosen automatically, and never overwrites the original (but it will silently
overwrite an earlier cropped version). For example, if the input is "moon.jpg"
then the output is "moon-cropped.jpg". With **Split** enabled, the two
halves are named like `moon-cropped-A.jpg` and `moon-cropped-B.jpg`.

Images are automatically scaled to fit onscreen in **10%** display-size steps
(e.g. 100%, 90%, 80%, …). While dragging, the cropped image boundary will snap
to a multiple of 8 or 16 pixels; this represents the limitation that the
upper-left corner must be at a multiple of the iMCU blocks.

### Split mode (GTK)

1. Enable **Split** on the toolbar (the Crop button becomes **Crop&Split**).
2. Drag the red line horizontally to move it; add vertices with a click on the
   line, or right-click for **Create vertex point** / **Reset**.
3. Vertices can be dragged freely so the cut follows page edges or irregular
   shapes. Zoom is preserved when you move to the next image.
4. Choose **Fill with transparency (PNG)** or a solid **Split fill color**
   (shown beside the crop details when the cut has vertices).

## Keyboard shortcuts (GTK)

| Shortcut | Action |
| --- | --- |
| `Ctrl+O` | Open File... |
| `Ctrl+D` | Open Dir... |
| Open combo | Choose **Open File...** or **Open Dir...** |
| `Ctrl+C` / `Enter` | Crop (save) |
| `Ctrl+S` | Toggle Split mode |
| `Ctrl+Z` | Undo last crop/split/rotate change |
| `Ctrl+Y` | Redo |
| `Ctrl+Shift+Z` | Walk back through distinct crop areas saved when changing images (one older region per press) |
| `←` / `→` | Move split line horizontally (0.25%; Split mode) |
| `Shift+←` / `Shift+→` | Move crop left edge (0.25%) |
| `Shift+↑` / `Shift+↓` | Move crop bottom edge (0.25%) |
| `Escape` / `↓` / `n` | Next image (when available) |
| `↑` | Previous image (when available) |
| `s` | Save and stay on current image |
| `q` | Quit |
| `,` / `<` | Rotate left |
| `.` / `>` | Rotate right |
| `h` `j` `k` `l` | Nudge crop left / down / up / right |
| `H` `J` `K` `L` | Resize crop edges |
| `z` / `Ctrl++` | Zoom in (10%) |
| `Z` / `Ctrl+-` | Zoom out (10%) |
| `Ctrl` + mouse wheel | Zoom in / out (10%) |

When more than one image is loaded, the window title shows
`Tranchilo - filename (current/total)`.

## Prerequisites

Tranchilo is written in Python and requires the following packages:

 * Debian: python3, python3-pil, python3-pil.imagetk, libjpeg-turbo-progs
   (python-tkinter, python-imaging, python-imaging-tk, libjpeg-progs on older systems),
   and libimage-exiftool-perl.
 * Fedora: `dnf install python2-pillow  libjpeg-turbo-utils  pygtk2 pygtk2-libglade  ImageMagick  and perl-Image-ExifTool python3-pillow-tk`.

The specific external programs required are:

 * `jpegtran` to crop jpeg images (debian package: libjpeg-turbo-progs or libjpeg-progs)
 * `exiftool` to clear the EXIF rotation flag from jpeg output images (debian package: libimage-exiftool-perl)
 * `convert` to rotate and crop other image types (debian package: imagemagick or graphicsmagick-imagemagick-compat)
 * `magick` on Windows (download from ImageMagick and install)
 * Optional for Deskew Auto: Python packages `deskew` and `scikit-image`
   (`pip install deskew scikit-image`) — Hough-based skew detection for scans.

## Installation

Although there are packages in the making, for a system-wide install, first make sure
prerequisites are met for your system and the "flavor" of Tranchilo you want to install.
For the GTK version, you may skip the TK dependencies. But make sure `jpegtran`, `exiftool`
and `convert` are installed.

Optional Python deps (Pillow, PyGObject, and deskew extras) are listed in
`requirements.txt`. On Debian/Ubuntu, prefer the apt packages from **Prerequisites**
above; use pip only for Deskew Auto or for a venv:

    $ pip install -r requirements.txt

Then do this on command line after cloning this repo:

    $ sudo bash ./install.sh -p /usr -P /usr/bin/python3

Where the _-p_ flag installs under the given prefix (`/usr/bin`, site-packages,
`/usr/share`). Flag _-P_ selects the Python used to resolve site-packages (must
be Python 3). You may set `-f gtk` or `-f tk` to force a flavor; by default the
script picks GTK3 (PyGObject) when available, otherwise tkinter.

For a user-local install without sudo:

    $ bash ./install.sh -u -P /usr/bin/python3

The GTK install places the `tranchilo` command on your PATH (modules stay
importable via site-packages / `~/lib/python`). To run from the repo without
installing:

    $ ./tranchilo.py

## Development status

Tranchilo is maintained by [@kapis](https://codeberg.org/kapis) as a feature fork of
the original [cropgui](https://codeberg.org/jepler/cropgui) by @jepler.

The project was forked to be useful for [Bitarkivo.org](https://bitarkivo.org), which is a digitalized repository of Esperanto magazines.

Please open issues and pull requests on the Tranchilo repository:
[codeberg.org/kapis/tranchilo](https://codeberg.org/kapis/tranchilo).

## License

Tranchilo is available under the terms of the GNU GPL version 2 or later
(same license as upstream cropgui).

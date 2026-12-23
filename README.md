# LinkEffekt Support

LinkEffekt streams audio and MIDI between music apps and devices: on one iPhone or iPad, over the local network via Ableton Link Audio, or over the internet (Online mode). Four AUv3 plugins for iPhone and iPad (**Send**, **Receive**, **Receive Instrument**, **MIDI**) and a menu bar app for MIDI controllers on the Mac.

**Website & Manual:** https://linkeffekt.com/

**App Store:** https://apps.apple.com/app/linkeffekt/id6759493415

## Contact

For support, feedback, or bug reports: **hello@linkeffekt.com**

Please include your host app and your device, and attach the diagnostics (LinkEffekt app, Share diagnostics).

## Requirements

- iOS 15 or later on iPhone and iPad; MIDI on the Mac needs Apple Silicon and macOS 14 or later
- Any AUv3 host app (AUM, Logic Pro, Cubasis, GarageBand, Drambo, Loopy Pro, …)
- Receiving in Ableton Live: Live 12.4 or later on the same local network

## Privacy

See the [Privacy Policy](https://linkeffekt.com/privacy.html) (source: [PRIVACY.md](PRIVACY.md)).

## Stylesheet and script version

Every page loads `style.css?v=<checksum>` and `theme.js?v=<checksum>`; the homepage loads `home.css?v=<n>` instead of both. After any change to one of them, set the new value (`shasum style.css | cut -c1-8`, same for `theme.js`) in every page; otherwise browsers pair the new page with the old cached file. Guides such as `ableton-ipad.html` load `guide.css?v=<checksum>` on top of `style.css`; the same rule applies. The header is one and the same on every page, homepage included: its layout lives only in `head.css?v=<checksum>` (loaded right after the page's stylesheet), the markup is identical (Tutorials, Manual, Contact, the current page with `aria-current`, the light and dark switch before the links on pages that have it), so logo and links stand in the same place on every page and at every width; check that with a measurement at 320 to 1440 px after any change. Every guide gets an entry on `tutorials.html`, which is linked as Tutorials in the header of every page, and a line in `sitemap.xml`. `licenses.html` is generated from the app repo (`python3 Scripts/open-source-licenses.py <this folder>`, with `--mac-plugin` on the branch for the Mac plugin); do not edit it by hand.

## Light and dark

All pages share one palette and one switch: they follow the system setting until the reader picks a mode with the switch in the header, and the choice (localStorage `le-theme`) carries over to every page. Each page sets it in a one-line script in the head, before the stylesheet paints; `theme.js` runs the switch.

## Home page devices

`img/home/ipad-receive.webp` and `img/home/iphone-send.webp` are real screenshots in Apple's product bezels, built with `Scripts/home-device-mockup.py` in the LinkEffekt repo (the bezels stay there, outside this public repo). Apple's rules: bezel unchanged, no shadow or tilt, nothing overlapping a device, at least 200 px tall on screen; the App Store badge is Apple's artwork, black on light pages and white on dark ones, with a quarter of its height as clear space.

## Colour fields

Every field with its own background should look balanced in itself and on the page; the usual way is the same visible space above its first and below its last content, at every width, set while designing. Where the layout stacks boxes on a phone, each becomes a band of its own and gets the section gap at both colour edges. `.githooks/pre-commit` runs `farbflaechen.mjs` from the Website-System on every commit that touches HTML or CSS (all pages, 320 to 1440 px) and lists bands that are clearly uneven; it does not block, each one is looked at. Activate once per clone with `git config core.hooksPath .githooks`.

## Manual as PDF

`linkeffekt-manual.pdf` is built from `manual.html` by `scripts/manual-pdf.py` (reportlab, Archivo from `fonts/`, Apple Symbols for the few signs Archivo lacks), never by printing the page. Lines hold about 78 characters, chapters run on and start a new page only when less than 30 percent of it is left, folded parts are open, links inside the manual jump within the PDF and links to other pages go to linkeffekt.com; the quick start is the one black page. The pre-commit hook rebuilds the PDF whenever `manual.html`, a picture in `img/manual`, the font, the logo or the script changes, and adds it to the commit. It needs Python 3 with reportlab, fontTools (with brotli), Pillow and BeautifulSoup. `robots.txt` keeps search engines on `manual.html` instead of the PDF.

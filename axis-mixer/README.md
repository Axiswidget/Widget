# AXIS 4K Vision Mixer

A multicam switcher for BELABOX on the Rock 5T, controlled from your iPhone over Tailscale.

* **Cameras:** your HDMI camera and the DJI Pocket 3 on USB, both live at once. Any camera you plug in gets a button by itself.
* **Switching:** a smooth **FADE** or an instant **CUT**, done on the box. The phone only sends the tap, so a slow or dropping phone connection can never make a fade stutter.
* **Sound:** one sound for the whole stream. **USB audio** (the Pocket 3 mic, or a USB mic if you plug one in) is the default, or **HDMI audio**. The other cameras' audio is never used. There's a big **Mute** button.
* **Output:** the finished 4K programme goes to BELABOX's own encoder. Bonding, the bitrate guardian and SRT all work as normal.

## Install (once)

1. In belaUI, **Stop** the stream.
2. On your Windows laptop, open PowerShell: `ssh user@belabox.local`.
3. Paste:
   ```
   cd ~/Widget && git pull && cd axis-mixer && sudo ./install.sh
   ```
4. It ends by printing the address for your iPhone, e.g. `http://belabox.tail1234.ts.net:8181`.

## Use

1. **Camera setup:** HDMI camera on, with clean HDMI out. Pocket 3 plugged in by USB, in **webcam mode**.
2. In belaUI, pick the pipeline **`custom/axis_mixer_4k`** and press **Start**.
3. On the iPhone (Tailscale app on), open the address in **Safari**, then **Share → Add to Home Screen** for a one-tap **AXIS** button.
4. Tap **FADE** or **CUT** on a camera. **Lock** (top) stops pocket taps while walking.

The page shows:

* which camera is **ON AIR**, and every camera's resolution, frame rate and connection;
* whether the 4K output is reaching BELABOX, its frame rate and any dropped frames;
* the box's CPU load, temperature, Tailscale name, and the link to your phone.

If the phone loses signal, the stream carries on untouched and the page reconnects by itself. A tap that can't get through within 10 s is **not** done later. The phone tells you "not switched – tap again", so a camera never changes by surprise.

**Your HDMI camera sends 29.97 fps.** If HDMI is your main camera, set **Output → 4K 29.97** on the page, then Stop/Start in belaUI. With 4K 30, one frame is repeated about every 33 s while HDMI is live.

## Light on the box

* Previews only run while a phone is watching, and stop by themselves a few seconds after you close the page. **Camera previews → Off** stops them completely. They are small separate pictures and never part of the 4K stream. Over mobile data they use about 0.2–0.4 Mbps.
* Only one sound is captured. The other cameras' audio isn't opened at all.
* The health figures are read every 2 s from the system (no extra software).

## Tailscale

* The installer makes sure Tailscale starts at boot. It also keeps Tailscale **out of BELABOX's bonding**, so the stream only uses your real connections.
* No port forwarding, no extra app or subscription. The page is only reachable from your own Tailscale devices, or from the same Wi-Fi/hotspot as the box.
* **Do this once:** in the Tailscale admin console, open the BELABOX machine and choose **Disable key expiry**. Otherwise Tailscale logs the box out after about 6 months, maybe mid-trip.

## Check it

```
cd ~/Widget/axis-mixer && sudo ./selftest.sh
```

Run it once before streaming and once while streaming. It checks the service, the cameras, the 4K frame rate and dropped frames, temperature, Tailscale and the pipeline.

The camera/hardware probe measures what this Rock 5T can do (needs the cameras plugged in and on, not streaming):

```
cd ~/Widget/axis-mixer && sudo systemctl stop axis-mixer && sudo python3 probe.py; sudo systemctl start axis-mixer
```

## Single camera without the mixer

The mixer keeps both cameras open. To use BELABOX's normal HDMI 4K or USB 4K pipelines instead, run `sudo systemctl stop axis-mixer`, and `sudo systemctl start axis-mixer` to bring it back.

## Undo

```
cd ~/Widget/axis-mixer && sudo ./uninstall.sh
```

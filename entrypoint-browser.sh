#!/bin/bash
set -e

echo "=== Bale Browser Setup ==="

# Clean up ALL stale Chromium and Xvfb lock files
echo "Cleaning stale locks..."
rm -f /app/session/SingletonLock \
       /app/session/SingletonCookie \
       /app/session/SingletonSocket \
       /app/session/Default/LOCK \
       /app/session/Default/LOG \
       /tmp/.X99-lock \
       /tmp/.X11-unix/X99 2>/dev/null || true

# Start Xvfb virtual display on :99 — -s 0 disables screensaver at X server level
echo "Starting virtual display..."
Xvfb :99 -screen 0 1280x900x24 -ac -nolisten tcp -s 0 &
XVFB_PID=$!
sleep 2

export DISPLAY=:99

# Disable screensaver, DPMS and blank screen aggressively
xset s off 2>/dev/null || true
xset s noblank 2>/dev/null || true
xset s 0 0 2>/dev/null || true
xset -dpms 2>/dev/null || true

# Start x11vnc connected to the Xvfb display
echo "Starting x11vnc..."
x11vnc -display :99 -nopw -listen 0.0.0.0 -rfbport 5900 -forever -shared -bg \
       -noxdamage -noxrecord -noxfixes -nomodtweak -nobell -noscr -nowireframe \
       -o /tmp/x11vnc.log
sleep 1

# Keep-alive: move mouse every 20 seconds to prevent any blanking
(while true; do
    DISPLAY=:99 xdotool mousemove --sync 640 450 2>/dev/null || true
    sleep 20
done) &

# Start websockify + noVNC proxy on port 6080
echo "Starting noVNC on port 6080..."
ln -sf /usr/share/novnc/vnc_auto.html /usr/share/novnc/index.html
websockify --web=/usr/share/novnc 0.0.0.0:6080 localhost:5900 &
sleep 1

echo "=== noVNC is ready ==="
echo "Open http://<your-vps-ip>:6080 in your browser"
echo "Starting Bale login..."

# Run the login helper with visible browser on the virtual display
export DISPLAY=:99
python3 setup_login.py

echo "=== Login complete. Session saved. ==="
echo "You can now restart bale-monitor to use the session."

# Keep container running so noVNC stays accessible
wait $XVFB_PID

wait $XVFB_PID

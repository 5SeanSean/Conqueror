#!/usr/bin/env python3
"""
ELEGOO Conqueror - Hand Tracking Auto Mode + Smart Scene Description
- Manual: WASD drive, arrow keys head
- Auto: head follows largest hand to keep it centered
- Vision description only on significant scene change or every 5 seconds
- High-quality video display (original resolution scaled to window)
"""
import socket, json, cv2, threading, time, tkinter as tk, queue, base64, requests
from PIL import Image, ImageTk
import numpy as np

# ==========================================================
# Configuration
# ==========================================================
ROBOT_IP = "192.168.4.1"
COMMAND_PORT = 100
STREAM_URL = f"http://{ROBOT_IP}:81/stream"

MAX_SPEED = 255
HEAD_STEP = 2
HEAD_UPDATE_INTERVAL = 0.08
HEAD_PAN_MIN, HEAD_PAN_MAX, HEAD_PAN_CENTER = 0, 180, 90
HEAD_TILT_MIN, HEAD_TILT_MAX, HEAD_TILT_CENTER = 0, 180, 90

DIR_FORWARD, DIR_BACKWARD, DIR_LEFT, DIR_RIGHT, DIR_STOP = 1,2,3,4,9

# Vision settings
OLLAMA_URL = "http://localhost:11434/api/generate"
VISION_MODEL = "llava:7b"
DESCRIPTION_INTERVAL = 5.0          # max seconds between descriptions
CHANGE_THRESHOLD = 0.05             # 5% pixel difference triggers new description
DESCRIPTION_PROMPT = "Describe what is new or changed since the last description, in one short sentence."

# ==========================================================
# Robot Controller (same as before)
# ==========================================================
class RobotController:
    def __init__(self, ip=ROBOT_IP, port=COMMAND_PORT):
        self.ip = ip
        self.port = port
        self.sock = None
        self.connected = False
        self.send_queue = queue.Queue()
        self.last_sent_raw = None
        self.last_pan = None
        self.last_tilt = None
        self.running = True
        threading.Thread(target=self._sender_loop, daemon=True).start()
        threading.Thread(target=self._heartbeat_loop, daemon=True).start()
        self.connect()

    def connect(self):
        if self.sock:
            try: self.sock.close()
            except: pass
        self.sock = None
        self.connected = False
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(3.0)
            s.connect((self.ip, self.port))
            s.settimeout(None)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.sock = s
            self.connected = True
            threading.Thread(target=self._drain_receiver, daemon=True).start()
            print(f"Connected to robot at {self.ip}:{self.port}")
        except Exception as e:
            print(f"Robot not reachable: {e}")

    def _drain_receiver(self):
        sock = self.sock
        while self.connected and sock is self.sock:
            try:
                data = sock.recv(256)
                if not data: break
            except: break
        if sock is self.sock:
            self.connected = False
            self.sock = None

    def _sender_loop(self):
        while self.running:
            raw = self.send_queue.get()
            if raw is None: break
            if not self.connected or self.sock is None: continue
            try: self.sock.sendall(raw)
            except: self.connected = False; self.sock = None

    def send(self, cmd):
        if not self.connected or self.sock is None: return False
        try:
            msg = json.dumps(cmd, separators=(',', ':')).encode()
            if msg == self.last_sent_raw: return True
            self.last_sent_raw = msg
            self.send_queue.put_nowait(msg)
            return True
        except: return False

    def _heartbeat_loop(self):
        while self.running:
            if self.connected:
                try: self.send_queue.put_nowait(b"{Heartbeat}")
                except: pass
            time.sleep(1.0)

    def drive(self, direction, speed):
        self.send({"N":102, "D1":int(direction), "D2":int(speed)})

    def stop(self):
        self.send({"N":102, "D1":DIR_STOP, "D2":0})

    def set_head_pan(self, angle):
        angle = max(HEAD_PAN_MIN, min(HEAD_PAN_MAX, int(angle)))
        if angle == self.last_pan: return
        self.last_pan = angle
        self.send({"N":5, "D1":1, "D2":angle})

    def set_head_tilt(self, angle):
        angle = max(HEAD_TILT_MIN, min(HEAD_TILT_MAX, int(angle)))
        if angle == self.last_tilt: return
        self.last_tilt = angle
        self.send({"N":5, "D1":2, "D2":angle})

    def set_mode(self, mode):
        self.send({"N":101, "D1":mode})

    def standby(self):
        self.send({"N":100})

    def close(self):
        self.running = False
        try: self.send_queue.put_nowait(None)
        except: pass
        if self.sock:
            try: self.sock.close()
            except: pass

# ==========================================================
# Vision Helper (Ollama)
# ==========================================================
class VisionHelper:
    @staticmethod
    def describe_image(image_bgr, prompt=DESCRIPTION_PROMPT):
        # Resize only for model input (keep original for quality display)
        h,w = image_bgr.shape[:2]
        size = 448
        scale = size / max(h,w)
        nw, nh = int(w*scale), int(h*scale)
        resized = cv2.resize(image_bgr, (nw, nh))
        canvas = np.zeros((size, size, 3), dtype=np.uint8)
        x = (size - nw)//2
        y = (size - nh)//2
        canvas[y:y+nh, x:x+nw] = resized
        _, enc = cv2.imencode('.jpg', canvas, [cv2.IMWRITE_JPEG_QUALITY, 80])
        img_b64 = base64.b64encode(enc).decode()
        payload = {
            "model": VISION_MODEL,
            "prompt": prompt,
            "images": [img_b64],
            "stream": False
        }
        try:
            r = requests.post(OLLAMA_URL, json=payload, timeout=15)
            if r.status_code == 200:
                return r.json().get("response", "No response.")
            else:
                return f"Ollama error: {r.status_code}"
        except Exception as e:
            return f"Vision error: {str(e)}"

# ==========================================================
# Gesture & Hand Tracker (MediaPipe)
# ==========================================================
class HandTracker:
    def __init__(self):
        self.available = False
        try:
            import mediapipe as mp
            self.mp = mp
            self.hands = self.mp.solutions.hands.Hands(
                static_image_mode=False,
                max_num_hands=2,
                min_detection_confidence=0.7,
                min_tracking_confidence=0.5
            )
            self.draw = self.mp.solutions.drawing_utils
            self.available = True
            print("MediaPipe Hands initialized.")
        except Exception as e:
            print(f"MediaPipe error: {e}")

    def process(self, bgr_frame):
        """Returns annotated frame, gesture text, and (cx,cy) of largest hand or None."""
        if not self.available:
            return bgr_frame, "No MediaPipe", None
        rgb = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
        results = self.hands.process(rgb)
        annotated = bgr_frame.copy()
        gesture = "No hand"
        hand_center = None
        if results.multi_hand_landmarks:
            # Find largest hand (by bounding box)
            max_area = 0
            for hand_landmarks in results.multi_hand_landmarks:
                self.draw.draw_landmarks(
                    annotated, hand_landmarks, self.mp.solutions.hands.HAND_CONNECTIONS
                )
                # Get wrist and middle finger MCP to estimate center
                xs = [lm.x for lm in hand_landmarks.landmark]
                ys = [lm.y for lm in hand_landmarks.landmark]
                xmin, xmax = min(xs), max(xs)
                ymin, ymax = min(ys), max(ys)
                area = (xmax-xmin)*(ymax-ymin)
                if area > max_area:
                    max_area = area
                    cx = int((xmin+xmax)/2 * bgr_frame.shape[1])
                    cy = int((ymin+ymax)/2 * bgr_frame.shape[0])
                    hand_center = (cx, cy)
            gesture = "Hand detected"
        return annotated, gesture, hand_center

# ==========================================================
# Scene Change Detector
# ==========================================================
class SceneChangeDetector:
    def __init__(self, threshold=CHANGE_THRESHOLD):
        self.prev_gray = None
        self.threshold = threshold

    def has_changed(self, frame):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        if self.prev_gray is None:
            self.prev_gray = gray
            return True
        diff = cv2.absdiff(gray, self.prev_gray)
        non_zero = np.count_nonzero(diff > 30)  # pixel intensity change threshold
        total = gray.shape[0] * gray.shape[1]
        change_ratio = non_zero / total
        self.prev_gray = gray
        return change_ratio > self.threshold

# ==========================================================
# Main GUI (Fullscreen, Overlay, Auto Hand Tracking, Smart Vision)
# ==========================================================
class RobotGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("Elegoo Conqueror - Hand Tracking Auto Mode")
        self.root.attributes('-fullscreen', True)
        self.root.bind("<Escape>", lambda e: self.on_closing())

        self.robot = RobotController()
        self.hand_tracker = HandTracker()
        self.change_detector = SceneChangeDetector()

        # Control flags
        self.auto_mode = False
        self.speed = MAX_SPEED
        self.pan_angle = HEAD_PAN_CENTER
        self.tilt_angle = HEAD_TILT_CENTER
        self.keys = {
            'w':False, 's':False, 'a':False, 'd':False,
            'Up':False, 'Down':False, 'Left':False, 'Right':False
        }
        self.last_motion_state = None
        self.running = True

        # Shared frame buffer (full resolution)
        self.current_frame = None
        self.frame_lock = threading.Lock()

        # Vision queue and timing
        self.vision_queue = queue.Queue(maxsize=1)
        self.vision_result = "Waiting for vision..."
        self.last_vision_time = 0
        threading.Thread(target=self._vision_worker, daemon=True).start()

        # GUI widgets
        self.video_label = tk.Label(root, bg='black')
        self.video_label.pack(fill=tk.BOTH, expand=True)

        # Overlay (bottom left)
        self.overlay = tk.Frame(root, bg='#222222', bd=0)
        self.overlay.place(relx=0.01, rely=0.85, anchor='sw', relwidth=0.5, height=140)

        self.mode_btn = tk.Button(
            self.overlay, text="Manual Mode", command=self.toggle_mode,
            bg='#0066cc', fg='white', font=('Arial', 12, 'bold')
        )
        self.mode_btn.pack(side=tk.TOP, anchor='nw', padx=5, pady=5)

        self.gesture_var = tk.StringVar(value="Gesture: --")
        tk.Label(self.overlay, textvariable=self.gesture_var,
                 bg='#222222', fg='#88ff88', font=('Arial', 10), anchor='w',
                 wraplength=400).pack(side=tk.TOP, anchor='nw', padx=5, pady=2, fill=tk.X)

        self.vision_var = tk.StringVar(value="Vision: --")
        tk.Label(self.overlay, textvariable=self.vision_var,
                 bg='#222222', fg='#ffaa88', font=('Arial', 10), anchor='w',
                 wraplength=400).pack(side=tk.TOP, anchor='nw', padx=5, pady=2, fill=tk.X)

        self.status_var = tk.StringVar(value="Ready")
        tk.Label(self.overlay, textvariable=self.status_var,
                 bg='#222222', fg='#aaaaaa', font=('Arial', 9)).pack(side=tk.TOP, anchor='nw', padx=5, pady=2)

        self._bind_keys()

        # Threads
        threading.Thread(target=self._video_loop, daemon=True).start()
        threading.Thread(target=self._motor_loop, daemon=True).start()
        threading.Thread(target=self._head_loop, daemon=True).start()
        threading.Thread(target=self._watchdog_loop, daemon=True).start()
        threading.Thread(target=self._auto_head_loop, daemon=True).start()
        threading.Thread(target=self._smart_vision_loop, daemon=True).start()

    # ---------- UI / Mode ----------
    def toggle_mode(self):
        self.auto_mode = not self.auto_mode
        if self.auto_mode:
            self.mode_btn.config(text="Auto Mode (ON)", bg='#008800')
            self.status_var.set("Auto mode: head follows hand")
            self.robot.stop()
        else:
            self.mode_btn.config(text="Manual Mode", bg='#0066cc')
            self.status_var.set("Manual mode: use WASD + arrows")

    def _bind_keys(self):
        for key in self.keys:
            self.root.bind(f"<KeyPress-{key}>", lambda e, k=key: self._set_key(k, True))
            self.root.bind(f"<KeyRelease-{key}>", lambda e, k=key: self._set_key(k, False))

    def _set_key(self, key, pressed):
        if not self.auto_mode:
            self.keys[key] = pressed

    # ---------- Motor loop (manual driving) ----------
    def _motor_loop(self):
        while self.running:
            if self.auto_mode:
                time.sleep(0.05)
                continue
            fb = (1 if self.keys['w'] else 0) - (1 if self.keys['s'] else 0)
            turn = (1 if self.keys['d'] else 0) - (1 if self.keys['a'] else 0)
            if fb > 0:
                new_state = ("forward", self.speed)
            elif fb < 0:
                new_state = ("backward", self.speed)
            elif turn > 0:
                new_state = ("right", self.speed)
            elif turn < 0:
                new_state = ("left", self.speed)
            else:
                new_state = ("stop", 0)
            if new_state != self.last_motion_state:
                if new_state[0] == "forward":
                    self.robot.drive(DIR_FORWARD, self.speed)
                elif new_state[0] == "backward":
                    self.robot.drive(DIR_BACKWARD, self.speed)
                elif new_state[0] == "right":
                    self.robot.drive(DIR_RIGHT, self.speed)
                elif new_state[0] == "left":
                    self.robot.drive(DIR_LEFT, self.speed)
                else:
                    self.robot.stop()
                self.last_motion_state = new_state
            time.sleep(0.02)

    # ---------- Manual head control ----------
    def _head_loop(self):
        while self.running:
            if self.auto_mode:
                time.sleep(HEAD_UPDATE_INTERVAL)
                continue
            changed = False
            if self.keys['Left']:
                self.pan_angle += HEAD_STEP
                changed = True
            if self.keys['Right']:
                self.pan_angle -= HEAD_STEP
                changed = True
            if self.keys['Up']:
                self.tilt_angle -= HEAD_STEP
                changed = True
            if self.keys['Down']:
                self.tilt_angle += HEAD_STEP
                changed = True
            if changed:
                self.pan_angle = max(HEAD_PAN_MIN, min(HEAD_PAN_MAX, self.pan_angle))
                self.tilt_angle = max(HEAD_TILT_MIN, min(HEAD_TILT_MAX, self.tilt_angle))
                self.robot.set_head_pan(self.pan_angle)
                self.robot.set_head_tilt(self.tilt_angle)
            time.sleep(HEAD_UPDATE_INTERVAL)

    # ---------- Auto mode: head follows hand ----------
    def _auto_head_loop(self):
        while self.running:
            if not self.auto_mode or self.current_frame is None:
                time.sleep(0.1)
                continue
            with self.frame_lock:
                frame = self.current_frame.copy()
            if frame is None:
                time.sleep(0.1)
                continue
            # Get hand center from tracker
            _, _, hand_center = self.hand_tracker.process(frame)  # process again but we already have it? We'll reuse.
            # Actually we already have hand_center from video loop? No, we must compute again or store.
            # Better: In video loop we already compute hand_center, but we don't store it. Let's recompute here.
            # To avoid double processing, we could store the latest hand_center from video loop.
            # Simpler: just compute again – it's cheap enough.
            _, _, hand_center = self.hand_tracker.process(frame)
            if hand_center is None:
                time.sleep(0.1)
                continue
            cx, cy = hand_center
            h_frame, w_frame = frame.shape[:2]
            # Error from center (pixels)
            err_x = cx - w_frame//2
            err_y = cy - h_frame//2
            # Proportional control (step size increases with error, max HEAD_STEP*2)
            step_factor = max(0.3, min(2.0, abs(err_x)/(w_frame//6)))
            pan_step = int(HEAD_STEP * step_factor * (1 if err_x>0 else -1))
            tilt_step = int(HEAD_STEP * -step_factor * (1 if err_y>0 else -1))
            new_pan = self.pan_angle - pan_step  # direction mapping
            new_tilt = self.tilt_angle - tilt_step
            new_pan = max(HEAD_PAN_MIN, min(HEAD_PAN_MAX, new_pan))
            new_tilt = max(HEAD_TILT_MIN, min(HEAD_TILT_MAX, new_tilt))
            if abs(new_pan - self.pan_angle) > 0:
                self.pan_angle = new_pan
                self.robot.set_head_pan(self.pan_angle)
            if abs(new_tilt - self.tilt_angle) > 0:
                self.tilt_angle = new_tilt
                self.robot.set_head_tilt(self.tilt_angle)
            time.sleep(0.1)  # smooth

    # ---------- Video capture (high quality) + hand drawing ----------
    def _video_loop(self):
        cap = None
        while self.running:
            if cap is None or not cap.isOpened():
                cap = cv2.VideoCapture(STREAM_URL)
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                # Ensure we get maximum quality (some cameras allow set)
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
            ret, frame = cap.read()
            if not ret:
                cap.release()
                cap = None
                time.sleep(1.0)
                continue

            # Store original full-res frame
            with self.frame_lock:
                self.current_frame = frame.copy()

            # Process hand tracking and drawing
            annotated, gesture_text, hand_center = self.hand_tracker.process(frame)
            self.gesture_var.set(gesture_text)

            # For display, resize to fit window while preserving aspect ratio (high quality)
            win_w = self.root.winfo_width()
            win_h = self.root.winfo_height()
            if win_w > 10 and win_h > 10:
                h, w = annotated.shape[:2]
                scale = max(win_w/w, win_h/h)
                new_w = int(w * scale)
                new_h = int(h * scale)
                display = cv2.resize(annotated, (new_w, new_h), interpolation=cv2.INTER_LANCZOS4)
                # Crop to exact window size if necessary
                if new_w > win_w:
                    start_x = (new_w - win_w)//2
                    display = display[:, start_x:start_x+win_w]
                if new_h > win_h:
                    start_y = (new_h - win_h)//2
                    display = display[start_y:start_y+win_h, :]
            else:
                display = annotated

            img = Image.fromarray(cv2.cvtColor(display, cv2.COLOR_BGR2RGB))
            imgtk = ImageTk.PhotoImage(image=img)
            self.root.after(0, self._update_image, imgtk)

            # Trigger smart vision check (separate thread to avoid blocking)
            if time.time() - getattr(self, '_last_vision_check', 0) > 0.5:
                self._last_vision_check = time.time()
                # Only submit if scene has changed OR max interval passed
                if self.change_detector.has_changed(frame) or (time.time() - self.last_vision_time) >= DESCRIPTION_INTERVAL:
                    if not self.vision_queue.full():
                        self.vision_queue.put(frame.copy())
                        self.last_vision_time = time.time()

        if cap:
            cap.release()

    def _update_image(self, imgtk):
        self.video_label.config(image=imgtk)
        self.video_label.image = imgtk

    # ---------- Vision worker (calls Ollama) ----------
    def _vision_worker(self):
        while self.running:
            try:
                frame = self.vision_queue.get(timeout=1)
                desc = VisionHelper.describe_image(frame)
                self.vision_result = desc
                self.root.after(0, lambda: self.vision_var.set(f"Vision: {desc}"))
                print(f"[Vision] {desc}")
            except queue.Empty:
                continue
            except Exception as e:
                print(f"Vision worker error: {e}")

    # ---------- Smart vision loop (just to keep the worker alive) ----------
    def _smart_vision_loop(self):
        # This is just a placeholder – the vision worker already processes queue.
        # We'll keep a dummy loop to avoid any threading issues.
        while self.running:
            time.sleep(1)

    # ---------- Watchdog reconnect ----------
    def _watchdog_loop(self):
        was_connected = self.robot.connected
        while self.running:
            now = self.robot.connected
            if was_connected and not now:
                self.root.after(0, self._on_disconnect)
            if not now:
                self.robot.connect()
                if self.robot.connected:
                    self.root.after(0, self._on_reconnect)
            was_connected = now
            time.sleep(3.0)

    def _on_disconnect(self):
        self.status_var.set("Disconnected – reconnecting...")

    def _on_reconnect(self):
        self.robot.set_head_pan(self.pan_angle)
        self.robot.set_head_tilt(self.tilt_angle)
        self.status_var.set("Reconnected")

    # ---------- Exit ----------
    def on_closing(self):
        self.running = False
        self.robot.stop()
        self.robot.close()
        self.root.destroy()

# ==========================================================
# Main
# ==========================================================
if __name__ == "__main__":
    root = tk.Tk()
    app = RobotGUI(root)
    root.mainloop()
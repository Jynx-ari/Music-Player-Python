import os
import sys
import subprocess
import time
import yt_dlp
import miniaudio
import threading
import random
from collections import deque
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, 
    QLineEdit, QPushButton, QLabel, QListWidget
)
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QFont

try:
    from dotenv import load_dotenv
    load_dotenv() 
except ImportError:
    pass



# Set stdout encoding to UTF-8
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

# Set stdout encoding to UTF-8
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

YTDL_OPTIONS = {
    'format': 'bestaudio/best',
    'noplaylist': False,
    'extract_flat': 'in_playlist', # Faster extraction for playlists
    'ignoreerrors': True,
    'quiet': True,
    'no_warnings': True,
    'default_search': 'auto',
}

class MusicPlayer:
    def __init__(self):
        self.queue = deque()
        self.current_song = None
        self.state = "STOPPED"  # PLAYING, PAUSED, STOPPED
        self.ffmpeg_process = None
        
        # Preload buffer: stores tuples of (song_data, process)
        self.preloaded_buffer = deque() 
        self.max_preload = 2
        
        self.device = None
        self.lock = threading.Lock()
        self.song_finished = False 
        self.waybar_path = "/tmp/current_song"
        self.status_callback = None

    def set_status_callback(self, callback):
        self.status_callback = callback

    def update_status(self, text):
        if self.status_callback:
            self.status_callback(text)

    def update_waybar(self, text):
        try:
            path = self.waybar_path if os.name != 'nt' else os.path.join(os.environ.get('TEMP', 'C:\\Temp'), 'current_song')
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        except Exception:
            pass

    def add_to_queue(self, query, is_playlist=False):
        def fetch():
            self.update_status("🔎 Fetching metadata...")
            try:
                with yt_dlp.YoutubeDL(YTDL_OPTIONS) as ytdl:
                    data = ytdl.extract_info(query, download=False)
                    
                    if not data:
                        self.update_status("❌ No data found")
                        return

                    if 'entries' in data:
                        entries = data['entries']
                        count = 0
                        for entry in entries:
                            if entry:
                                with self.lock:
                                    self.queue.append({
                                        'title': entry.get('title', 'Unknown'), 
                                        'url': entry.get('url') or entry.get('webpage_url'),
                                        'resolved': False
                                    })
                                count += 1
                                if count % 5 == 0:
                                    self.update_status(f"📦 Adding songs... ({count})")
                        self.update_status(f"✅ Added {count} songs")
                    else:
                        with self.lock:
                            self.queue.append({
                                'title': data.get('title', 'Unknown'), 
                                'url': data.get('webpage_url') or data.get('url'),
                                'resolved': False
                            })
                        self.update_status("✅ Song added")
                
                self.fill_preload_buffer()
            except Exception as e:
                self.update_status(f"❌ Error: {str(e)[:20]}...")
                print(f"❌ Error fetching: {e}")

        threading.Thread(target=fetch, daemon=True).start()






    def resolve_song(self, song_item):
        """Gets the actual direct stream URL for a song."""
        try:
            with yt_dlp.YoutubeDL(YTDL_OPTIONS) as ytdl:
                data = ytdl.extract_info(song_item['url'], download=False)
                return {
                    'title': data.get('title', song_item['title']),
                    'url': data.get('url'),
                    'resolved': True
                }
        except Exception as e:
            print(f"❌ Resolution Error: {e}")
            return None

    def _spawn_ffmpeg(self, url):
        ffmpeg_cmd = [
            'ffmpeg',
            '-reconnect', '1',  
            '-reconnect_at_eof', '1',
            '-reconnect_streamed', '1',
            '-reconnect_delay_max', '5',
            '-i', url,
            '-f', 's16le', '-acodec', 'pcm_s16le', '-ar', '44100', '-ac', '2', '-'
        ]
        return subprocess.Popen(ffmpeg_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def fill_preload_buffer(self):
        """Resolves and preloads the next songs in the queue."""
        with self.lock:
            while len(self.preloaded_buffer) < self.max_preload and self.queue:
                item = self.queue.popleft()
                
                self.update_status(f"⏳ Buffering: {item['title'][:20]}...")
                resolved_song = self.resolve_song(item)
                
                if resolved_song and resolved_song['url']:
                    try:
                        proc = self._spawn_ffmpeg(resolved_song['url'])
                        self.preloaded_buffer.append((resolved_song, proc))
                    except Exception as e:
                        print(f"❌ Preload Error: {e}")
                else:
                    print(f"⚠️ Could not resolve song: {item['title']}")

    def shuffle(self):
        with self.lock:
            # 1. Shuffle the unresolved queue
            items = list(self.queue)
            random.shuffle(items)
            self.queue = deque(items)
            
            # 2. Flush the buffer - remove currently preloaded songs and terminate them
            while self.preloaded_buffer:
                _, proc = self.preloaded_buffer.popleft()
                proc.terminate()
            
            self.update_status("🔀 Queue shuffled & buffer reset")
        
        # 3. Refill buffer from the new shuffled order
        threading.Thread(target=self.fill_preload_buffer, daemon=True).start()

    def toggle_pause(self):
        with self.lock:
            if self.state == "PLAYING":
                self.state = "PAUSED"
                self.update_status("⏸️ Paused")
            elif self.state == "PAUSED":
                self.state = "PLAYING"
                self.update_status("▶️ Playing")

    def stop(self):
        with self.lock:
            self.state = "STOPPED"
            if self.ffmpeg_process:
                self.ffmpeg_process.terminate()
            while self.preloaded_buffer:
                _, proc = self.preloaded_buffer.popleft()
                proc.terminate()
            self.current_song = None
            self.update_waybar("Stopped")
            self.update_status("⏹️ Stopped")

    def play_next(self, silent=False):
        with self.lock:
            self.song_finished = False 
            if self.ffmpeg_process:
                self.ffmpeg_process.terminate()
                self.ffmpeg_process.wait()
            
            if self.preloaded_buffer:
                self.current_song, self.ffmpeg_process = self.preloaded_buffer.popleft()
            elif self.queue:
                item = self.queue.popleft()
                self.update_status(f"⏳ Resolving {item['title'][:20]}...")
                resolved_song = self.resolve_song(item)
                if resolved_song and resolved_song['url']:
                    self.current_song = resolved_song
                    self.ffmpeg_process = self._spawn_ffmpeg(self.current_song['url'])
                else:
                    self.lock.release() 
                    self.play_next(silent)
                    self.lock.acquire()
                    return
            else:
                if not silent:
                    self.update_status("📭 Queue empty")
                self.state = "STOPPED"
                self.current_song = None
                self.update_waybar("Queue Empty")
                return

            self.state = "PLAYING"
            self.update_waybar(self.current_song['title'])
            self.update_status(f"🎶 Playing: {self.current_song['title'][:20]}...")

        threading.Thread(target=self.fill_preload_buffer, daemon=True).start()



class MusicUI(QMainWindow):
    def __init__(self, player):
        super().__init__()
        self.player = player
        self.player.set_status_callback(self.update_status_label)
        self.setWindowTitle("Kilo Music")
        
        # Floating window settings
        self.setFixedSize(400, 570)
        self.setWindowFlags(Qt.WindowType.WindowStaysOnTopHint)
        
        # Main Widget
        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        
        self.layout = QVBoxLayout(self.central_widget)
        self.layout.setContentsMargins(20, 20, 20, 20)
        self.layout.setSpacing(15)

        # --- Unified Input Section ---
        input_frame = QWidget()
        input_layout = QHBoxLayout(input_frame)
        input_layout.setContentsMargins(0, 0, 0, 0)
        
        self.main_entry = QLineEdit()
        self.main_entry.setPlaceholderText("Search song or paste playlist URL...")
        self.main_entry.returnPressed.connect(self.handle_input)
        
        self.add_btn = QPushButton("Add")
        self.add_btn.setFixedWidth(60)
        self.add_btn.clicked.connect(self.handle_input)
        
        input_layout.addWidget(self.main_entry)
        input_layout.addWidget(self.add_btn)
        self.layout.addWidget(input_frame)

        # --- Status Label ---
        self.status_label = QLabel("Ready")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setStyleSheet("color: #A0A0A0; font-size: 11px; font-style: italic;")
        self.layout.addWidget(self.status_label)

        # --- Now Playing Area ---
        self.np_label = QLabel("Stopped")
        self.np_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.np_label.setObjectName("nowPlayingLabel")
        self.np_label.setWordWrap(True)
        self.layout.addWidget(self.np_label)

        # --- Controls ---
        ctrl_frame = QWidget()
        ctrl_layout = QHBoxLayout(ctrl_frame)
        ctrl_layout.setContentsMargins(0, 0, 0, 0)
        ctrl_layout.setSpacing(10)

        btns = [
            ("⏮", lambda: self.player.play_next()),
            ("⏯", self.player.toggle_pause),
            ("⏭", lambda: self.player.play_next()),
            ("🔀", self.player.shuffle),
            ("⏹", self.player.stop),
        ]
        
        for text, callback in btns:
            btn = QPushButton(text)
            btn.setFixedSize(40, 40)
            btn.clicked.connect(callback)
            ctrl_layout.addWidget(btn)
            
        self.layout.addWidget(ctrl_frame)

        # --- Queue Display ---
        self.queue_header = QLabel("UP NEXT")
        self.queue_header.setObjectName("queueHeader")
        self.layout.addWidget(self.queue_header)
        
        self.queue_list = QListWidget()
        self.layout.addWidget(self.queue_list)

        # Timer for updates
        self.timer = QTimer()
        self.timer.timeout.connect(self.update_ui_loop)
        self.timer.start(1000)

    def update_status_label(self, text):
        # Use QTimer to clear status after 5 seconds
        self.status_label.setText(text)
        QTimer.singleShot(5000, lambda: self.status_label.setText("Ready"))

    def handle_input(self):
        query = self.main_entry.text().strip()
        if query:
            self.player.add_to_queue(query)
            self.main_entry.clear()

    def update_ui_loop(self):
        song = self.player.current_song['title'] if self.player.current_song else "Stopped"
        self.np_label.setText(f"🎶 {song}")
        
        self.queue_list.clear()
        with self.player.lock:
            # 1. First show the preloaded songs (they are the absolute next to play)
            for s, proc in self.player.preloaded_buffer:
                self.queue_list.addItem(f"⏳ {s['title']}")
            # 2. Then show the remaining unresolved queue
            for s in self.player.queue:
                self.queue_list.addItem(f"  {s['title']}")

    def run(self):
        self.show()



def master_generator(player, channels=2, sample_width=2):
    required_frames = yield None
    while True:
        if player.current_song is None or player.ffmpeg_process is None or player.song_finished:
            player.play_next(silent=True)
            if player.current_song is None:
                frames = required_frames if required_frames else 1024
                required_frames = yield b'\x00' * (frames * channels * sample_width)
                continue

        current_proc = player.ffmpeg_process
        source_pipe = current_proc.stdout
        
        while True:
            with player.lock:
                state = player.state
                if current_proc != player.ffmpeg_process or state == "STOPPED":
                    break
                if player.song_finished:
                    break

            frames = required_frames if required_frames else 1024
            if state == "PAUSED":
                required_frames = yield b'\x00' * (frames * channels * sample_width)
                continue

            required_bytes = frames * channels * sample_width
            sample_data = source_pipe.read(required_bytes)
            if not sample_data:
                with player.lock:
                    player.song_finished = True
                break
            required_frames = yield sample_data

        if current_proc:
            current_proc.terminate()
            current_proc.wait()

def playback_loop(player):
    try:
        with miniaudio.PlaybackDevice(
            output_format=miniaudio.SampleFormat.SIGNED16,
            nchannels=2,
            sample_rate=44100
        ) as device:
            player.device = device
            gen = master_generator(player)
            next(gen)
            device.start(gen)
            while True:
                time.sleep(1)
    except Exception as e:
        print(f"❌ Playback Error: {e}")

if __name__ == "__main__":
    app = QApplication(sys.argv)
    
    # Load external QSS style
    style_path = os.path.join(os.path.dirname(__file__), "style.qss")
    if os.path.exists(style_path):
        with open(style_path, "r", encoding="utf-8") as f:
            app.setStyleSheet(f.read())

    player = MusicPlayer()
    
    playback_thread = threading.Thread(target=playback_loop, args=(player,), daemon=True)
    playback_thread.start()

    player.fill_preload_buffer()

    ui = MusicUI(player)
    ui.run()
    sys.exit(app.exec())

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
    QLineEdit, QPushButton, QLabel, QListWidget, QSlider, QStyleOptionSlider
)
from PyQt6.QtCore import Qt, QTimer, QThread, pyqtSignal, QSize, QRectF
import urllib.request
from PyQt6.QtGui import QFont, QPixmap, QImage, QIcon, QPainter, QPainterPath, QColor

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





class ThumbnailDownloader(QThread):
    # Create a custom signal that sends raw bytes back safely
    data_downloaded = pyqtSignal(bytes)
    error_occurred = pyqtSignal()

    def __init__(self, url):
        super().__init__()
        self.url = url

    def run(self):
        try:
            headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
                'Accept': 'image/png,image/jpeg,image/*;q=0.8'
            }
            req = urllib.request.Request(self.url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as response:
                image_data = response.read()
                
            if image_data:
                # Safely emit the data back to the main GUI thread
                self.data_downloaded.emit(image_data)
            else:
                self.error_occurred.emit()
        except Exception as e:
            print(f"❌ Download Thread Error: {e}")
            self.error_occurred.emit()


class ModernSlider(QSlider):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setMinimumHeight(20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        opt = QStyleOptionSlider()
        self.initStyleOption(opt)

        # Groove geometry
        w = self.width()
        h = self.height()
        groove_h = 4
        groove_y = (h - groove_h) // 2
        
        groove_rect = QRectF(0, groove_y, w, groove_h)

        # Background Groove
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#333333"))
        painter.drawRoundedRect(groove_rect, 2, 2)

        # Progress Groove
        progress_width = int((self.value() / self.maximum()) * w) if self.maximum() > 0 else 0
        progress_rect = QRectF(0, groove_y, progress_width, groove_h)
        painter.setBrush(QColor("#BB86FC"))
        painter.drawRoundedRect(progress_rect, 2, 2)

        # Handle
        handle_radius = 6
        handle_x = progress_width - handle_radius
        handle_y = (h // 2) - handle_radius
        
        handle_rect = QRectF(handle_x, handle_y, handle_radius * 2, handle_radius * 2)
        
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(handle_rect)

        painter.end()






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
        self.lock = threading.RLock()
        self.song_finished = False 
        self.waybar_path = "/tmp/current_song"
        self.status_callback = None

        self.current_time = 0
        self.current_duration = 0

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
                # Try to get the best thumbnail
                thumb_url = data.get('thumbnail')
                if not thumb_url and 'thumbnails' in data:
                    thumbnails = data['thumbnails']
                    if thumbnails:
                        # Get the last one (usually highest res)
                        last_thumb = thumbnails[-1]
                        thumb_url = last_thumb.get('url') if isinstance(last_thumb, dict) else last_thumb

                title = data.get('title', song_item['title'])
                artist = data.get('artist') or data.get('uploader') or "Unknown Artist"
                
                if artist != "Unknown Artist" and title.lower().startswith(artist.lower()):
                    title = title[len(artist):].strip()
                    for sep in [" - ", " : ", " | ", " -", " :", " |"]:
                        if title.lower().startswith(sep.lower()):
                            title = title[len(sep):].strip()
                            break

                return {
                    'title': title,
                    'artist': artist,
                    'url': data.get('url'),
                    'thumbnail': thumb_url,
                    'duration': data.get('duration', 0),
                    'resolved': True
                }
        except Exception as e:
            print(f"❌ Resolution Error: {e}")
            return None

    def _spawn_ffmpeg(self, url, start_time=0):
        ffmpeg_cmd = ['ffmpeg']
        if start_time > 0:
            ffmpeg_cmd.extend(['-ss', str(start_time)])
        ffmpeg_cmd.extend([
            '-reconnect', '1',
            '-reconnect_at_eof', '1',
            '-reconnect_streamed', '1',
            '-reconnect_delay_max', '5',
            '-i', url,
            '-f', 's16le', '-acodec', 'pcm_s16le', '-ar', '44100', '-ac', '2', '-'
        ])
        return subprocess.Popen(ffmpeg_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def seek(self, seconds):
        proc_to_kill = None
        with self.lock:
            if not self.current_song or not self.current_song['url']:
                return
            self.current_time = seconds
            proc_to_kill = self.ffmpeg_process
        
        if proc_to_kill:
            proc_to_kill.terminate()
            proc_to_kill.wait()
            
        new_proc = self._spawn_ffmpeg(self.current_song['url'], start_time=seconds)
        
        with self.lock:
            self.ffmpeg_process = new_proc
            self.state = "PLAYING"

    def fill_preload_buffer(self):
        """Resolves and preloads the next songs in the queue."""
        while len(self.preloaded_buffer) < self.max_preload:
            item = None
            with self.lock:
                if self.queue:
                    item = self.queue.popleft()
            
            if not item:
                break
                
            self.update_status(f"⏳ Buffering: {item['title'][:20]}...")
            resolved_song = self.resolve_song(item)
            
            if resolved_song and resolved_song['url']:
                try:
                    proc = self._spawn_ffmpeg(resolved_song['url'])
                    with self.lock:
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
        # 1. Get the process and terminate it OUTSIDE the lock to avoid deadlock
        proc_to_kill = None
        with self.lock:
            self.song_finished = False 
            proc_to_kill = self.ffmpeg_process
        
        if proc_to_kill:
            proc_to_kill.terminate()
            proc_to_kill.wait()
        
        while True:
            song_to_play = None
            ffmpeg_proc = None
            current_item = None
            
            with self.lock:
                if self.preloaded_buffer:
                    song_to_play, ffmpeg_proc = self.preloaded_buffer.popleft()
                elif self.queue:
                    current_item = self.queue.popleft()
                    self.update_status(f"⏳ Resolving {current_item['title'][:20]}...")
                else:
                    if not silent:
                        self.update_status("📭 Queue empty")
                    self.state = "STOPPED"
                    self.current_song = None
                    self.update_waybar("Queue Empty")
                    return

            if not song_to_play and current_item:
                resolved = self.resolve_song(current_item)
                if resolved and resolved['url']:
                    song_to_play = resolved
                    ffmpeg_proc = self._spawn_ffmpeg(song_to_play['url'])
                else:
                    continue

            with self.lock:
                self.current_song = song_to_play
                self.ffmpeg_process = ffmpeg_proc
                self.state = "PLAYING"
                self.current_time = 0
                self.current_duration = self.current_song.get('duration', 0)
                self.update_waybar(self.current_song['title'])
                self.update_status(f"🎶 Playing: {self.current_song['title'][:20]}...")
            break

        threading.Thread(target=self.fill_preload_buffer, daemon=True).start()
    
    
class MusicUI(QMainWindow):
    def __init__(self, player):
        super().__init__()
        self.player = player
        self.player.set_status_callback(self.update_status_label)
        self.setWindowTitle("Kilo Music")
        
        # Compact window settings
        self.setFixedSize(400, 250)
        self.setWindowFlags(Qt.WindowType.WindowStaysOnTopHint)
        
        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        
        # Main Horizontal Layout
        self.main_layout = QHBoxLayout(self.central_widget)
        self.main_layout.setContentsMargins(10, 10, 10, 10)
        self.main_layout.setSpacing(10)
        
        # --- LEFT PANEL: Player ---
        self.left_panel = QWidget()
        self.left_layout = QVBoxLayout(self.left_panel)
        self.left_layout.setSpacing(5)
        self.left_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        
        # Album Art Placeholder
        self.album_art = QLabel()
        self.album_art.setFixedSize(120, 120)
        self.album_art.setObjectName("albumArt")
        self.album_art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.album_art.setScaledContents(True)
        self.left_layout.addWidget(self.album_art, alignment=Qt.AlignmentFlag.AlignCenter)

        # Song Info
        self.np_label = QLabel("TITLE - ARTIST")
        self.np_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.np_label.setObjectName("nowPlayingLabel")
        self.np_label.setWordWrap(True)
        self.left_layout.addWidget(self.np_label, alignment=Qt.AlignmentFlag.AlignCenter)
        
        # Give a little more breathing room for the song title and artist
        self.left_layout.addSpacing(10)
        
        # Progress Bar Section
        self.progress_layout = QHBoxLayout()
        self.time_current = QLabel("00:00")
        self.time_total = QLabel("00:00")
        self.slider = ModernSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.sliderReleased.connect(self.handle_seek)
        self.progress_layout.addWidget(self.time_current)
        self.progress_layout.addWidget(self.slider)
        self.progress_layout.addWidget(self.time_total)
        self.left_layout.addLayout(self.progress_layout)

        # Controls
        self.ctrl_layout = QHBoxLayout()
        self.ctrl_layout.setSpacing(50)
        self.ctrl_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        
        self.shuffle_btn = QPushButton()
        self.play_pause_btn = QPushButton()
        self.next_btn = QPushButton()
        
        self.shuffle_btn.setObjectName("shuffleBtn")
        self.play_pause_btn.setObjectName("playPauseBtn")
        self.next_btn.setObjectName("nextBtn")
        self.shuffle_btn.setIcon(QIcon("Assets/Shuffle.png"))
        self.play_pause_btn.setIcon(QIcon("Assets/Play.png"))  # Starts with play icon
        self.next_btn.setIcon(QIcon("Assets/Skip.png"))



        for btn in [self.shuffle_btn, self.play_pause_btn, self.next_btn]:
            btn.setFixedSize(25, 25)
            self.ctrl_layout.addWidget(btn)
        
        self.shuffle_btn.setIconSize(QSize(14, 14))
        self.play_pause_btn.setIconSize(QSize(14, 14))
        self.next_btn.setIconSize(QSize(14, 14))


            
        self.shuffle_btn.clicked.connect(self.player.shuffle)
        self.play_pause_btn.clicked.connect(self.handle_play_pause_toggle)
        self.next_btn.clicked.connect(lambda: self.player.play_next())
        
        self.left_layout.addLayout(self.ctrl_layout)
        self.main_layout.addWidget(self.left_panel, stretch=1)

        # --- RIGHT PANEL: Controls & Queue ---
        self.right_panel = QWidget()
        self.right_layout = QVBoxLayout(self.right_panel)
        self.right_layout.setSpacing(15)
        self.right_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # Input Section
        self.input_frame = QWidget()
        self.input_layout = QHBoxLayout(self.input_frame)
        self.input_layout.setContentsMargins(0, 0, 0, 0)
        
        self.main_entry = QLineEdit()
        self.main_entry.setPlaceholderText("SEARCH SONG OR PASTE PLAYLIST URL")
        self.main_entry.returnPressed.connect(self.handle_input)
        
        self.add_btn = QPushButton("ADD")
        self.add_btn.setFixedWidth(60)
        self.add_btn.clicked.connect(self.handle_input)
        
        self.input_layout.addWidget(self.main_entry)
        self.input_layout.addWidget(self.add_btn)
        self.right_layout.addWidget(self.input_frame)

        # Queue Section
        self.queue_header = QLabel("UP NEXT")
        self.queue_header.setObjectName("queueHeader")
        self.right_layout.addWidget(self.queue_header)
        
        self.queue_list = QListWidget()
        self.right_layout.addWidget(self.queue_list)

        # Status Label (Moved to bottom to push input higher)
        self.status_label = QLabel("Ready")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.status_label.setStyleSheet("color: #A0A0A0; font-size: 11px; font-style: italic;")
        self.right_layout.addWidget(self.status_label)
        
        self.main_layout.addWidget(self.right_panel, stretch=1)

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

    def handle_play_pause_toggle(self):
        self.player.toggle_pause()
        self.update_play_pause_icon()

    def update_play_pause_icon(self):
        if self.player.state == "PLAYING":
            self.play_pause_btn.setIcon(QIcon("Assets/Paused.png"))
        else:
            self.play_pause_btn.setIcon(QIcon("Assets/Play.png"))

    def update_ui_loop(self):
        song = self.player.current_song
        if song:
            display_text = f"{song.get('title', 'Unknown')} - {song.get('artist', 'Unknown Artist')}"
        else:
            display_text = "TITLE - ARTIST"
            
        self.np_label.setText(f"{display_text}")
        
        # Update thumbnail only if the song URL changed
        current_url = song.get('url') if song else None
        if current_url != getattr(self, 'last_song_url', None):
            self.last_song_url = current_url
            if current_url:
                thumb_url = song.get('thumbnail')
                if thumb_url:
                    self.update_thumbnail(thumb_url)
                else:
                    self.album_art.clear()
            else:
                self.album_art.clear()
        
        # Update times and slider
        curr = self.player.current_time
        dur = self.player.current_duration
        self.time_current.setText(self.format_time(curr))
        self.time_total.setText(self.format_time(dur))
        
        if dur > 0:
            self.slider.blockSignals(True)
            self.slider.setValue(int((curr / dur) * 100))
            self.slider.blockSignals(False)

        self.update_play_pause_icon()

        self.queue_list.clear()
        with self.player.lock:
            for s, proc in self.player.preloaded_buffer:
                self.queue_list.addItem(f"⏳ {s['title']}")
            for s in self.player.queue:
                self.queue_list.addItem(f"  {s['title']}")


    def format_time(self, seconds):
        mins = int(seconds // 60)
        secs = int(seconds % 60)
        return f"{mins:02d}:{secs:02d}"

    def handle_seek(self):
        if self.player.current_duration > 0:
            percent = self.slider.value() / 100
            seek_time = percent * self.player.current_duration
            self.player.seek(seek_time)

    def apply_thumbnail_to_ui(self, image_data):
        try:
            image = QImage()
            if image.loadFromData(image_data):
                # 1. Crop 16:9 YouTube thumbnail into a perfect square
                height = image.height()
                width = image.width()
                if width > height:
                    x_offset = (width - height) // 2
                    image = image.copy(x_offset, 0, height, height)

                raw_pixmap = QPixmap.fromImage(image)
                
                # 2. Scale the square artwork to fit the container target size
                w = self.album_art.width() if self.album_art.width() > 0 else 200
                h = self.album_art.height() if self.album_art.height() > 0 else 200
                
                scaled_pixmap = raw_pixmap.scaled(
                    w, h,
                    Qt.AspectRatioMode.KeepAspectRatio, 
                    Qt.TransformationMode.SmoothTransformation
                )
                
                # 3. CRITICAL: Clip the scaled image corners using a QPainter path
                # Create a blank transparent canvas matching the final scaled image size
                rounded_pixmap = QPixmap(scaled_pixmap.size())
                rounded_pixmap.fill(Qt.GlobalColor.transparent)
                
                painter = QPainter(rounded_pixmap)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                
                # Create a rounded rectangle clip path (8px matching your style.qss)
                path = QPainterPath()
                path.addRoundedRect(0, 0, scaled_pixmap.width(), scaled_pixmap.height(), 8, 8)
                painter.setClipPath(path)
                
                # Draw the original image onto the rounded mask canvas
                painter.drawPixmap(0, 0, scaled_pixmap)
                painter.end()
                
                # 4. Apply to UI
                self.album_art.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self.album_art.setScaledContents(False)
                self.album_art.setPixmap(rounded_pixmap)
                print("✂️ Thumbnail perfectly clipped inside the rounded border!")
            else:
                self.album_art.setText("Format Error")
        except Exception as gui_err:
            print(f"❌ GUI Layout Error: {gui_err}")


    def update_thumbnail(self, url):
        if not url:
            self.album_art.setText("No Image")
            return

        # Start the native Qt Thread
        self.downloader = ThumbnailDownloader(url)
        
        # Connect the thread signals to your GUI functions
        self.downloader.data_downloaded.connect(self.apply_thumbnail_to_ui)
        self.downloader.error_occurred.connect(lambda: self.album_art.setText("Fetch Failed"))
        
        self.downloader.start()

    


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
            
            with player.lock:
                player.current_time += len(sample_data) / (channels * sample_width * 44100)
            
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

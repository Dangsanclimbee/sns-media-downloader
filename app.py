import sys
import os
import requests
import yt_dlp
from PyQt5.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout,
                             QLineEdit, QPushButton, QLabel, QMessageBox, QProgressBar, 
                             QFileDialog, QListWidget, QListWidgetItem, QGroupBox, QCheckBox)
from PyQt5.QtGui import QPixmap, QImage
from PyQt5.QtCore import QThread, pyqtSignal, Qt, QSettings

# =====================================================================
# 0. [신규 추가] 콘솔 출력으로 인한 스레드 대드락(멈춤) 방지용 로거
# =====================================================================
class QuietLogger:
    def debug(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass

# =====================================================================
# 1. 유튜브 검색 워커 (목록 가져오기)
# =====================================================================
class SearchWorker(QThread):
    finished = pyqtSignal(list)
    error = pyqtSignal(str)

    def __init__(self, query):
        super().__init__()
        self.query = query

    def run(self):
        ydl_opts = {'quiet': True, 'extract_flat': True, 'logger': QuietLogger()}
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                res = ydl.extract_info(f"ytsearch50:{self.query}", download=False)
                entries = res.get('entries', [])
                
                results = []
                for entry in entries:
                    if entry.get('url'):
                        results.append({
                            'title': entry.get('title', '제목 없음'),
                            'url': entry.get('url'),
                            'checked': False
                        })
                self.finished.emit(results)
        except Exception as e:
            self.error.emit(str(e))

# =====================================================================
# 2. 미디어 정보 추출 백그라운드 워커 
# =====================================================================
class InfoWorker(QThread):
    finished = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(self, url):
        super().__init__()
        self.url = url

    def run(self):
        ydl_opts = {
            'quiet': True, 'skip_download': True, 'noplaylist': True,
            'color': 'no_color', 'logger': QuietLogger()
        }
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(self.url, download=False)
                
                img_data = None
                if info.get('thumbnail'):
                    try:
                        resp = requests.get(info['thumbnail'], timeout=5)
                        if resp.status_code == 200: img_data = resp.content
                    except: pass
                        
                result = {
                    'title': info.get('title', '제목 없음'),
                    'thumbnail_data': img_data
                }
                self.finished.emit(result)
        except Exception as e:
            self.error.emit(str(e))

# =====================================================================
# 3. 미디어 멀티 다운로드 백그라운드 워커 (오디오 인코딩 프리징 해결 버전)
# =====================================================================
class DownloadWorker(QThread):
    progress = pyqtSignal(int)
    status_signal = pyqtSignal(str)
    finished = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, urls, save_path, audio_only=False):
        super().__init__()
        self.urls = urls
        self.save_path = save_path
        self.audio_only = audio_only
        self.is_cancelled = False

    def cancel(self):
        self.is_cancelled = True

    def hook(self, d):
        if self.is_cancelled:
            raise Exception("사용자가 다운로드를 취소했습니다.")
            
        if d['status'] == 'downloading':
            try:
                total_bytes = d.get('total_bytes') or d.get('total_bytes_estimate')
                if total_bytes:
                    downloaded_bytes = d.get('downloaded_bytes', 0)
                    percent = int((downloaded_bytes / total_bytes) * 100)
                    self.progress.emit(percent)
                
                speed = d.get('_speed_str', '').strip()
                self.status_signal.emit(f"다운로드 중... (속도: {speed})")
            except: pass
        elif d['status'] == 'finished':
            self.progress.emit(100)
            self.status_signal.emit("다운로드 완료! 후처리(병합/변환) 중입니다...")

    def run(self):
        ydl_opts = {
            'outtmpl': os.path.join(self.save_path, '%(title)s.%(ext)s'),
            'progress_hooks': [self.hook],
            'quiet': True,
            'noplaylist': True,
            'color': 'no_color',
            'logger': QuietLogger(),
                        
            'overwrites': True,             # 동일한 이름의 파일이 있으면 무조건 덮어쓰기
            'keepvideo': False,             # 오디오 추출 후 원본(webm)을 확실히 삭제하라고 지시
            'postprocessor_args': {
                'default': ['-nostdin', '-y']       # [수정] FFmpeg이 터미널 입력을 대기하며 멈추는 현상 방지
            }
        }

        if self.audio_only:
            ydl_opts['format'] = 'bestaudio/best'
            ydl_opts['postprocessors'] = [{
                'key': 'FFmpegExtractAudio',
                'preferredcodec': 'mp3',
                'preferredquality': '192',
            }]
        else:
            ydl_opts['format'] = 'bestvideo[height<=1080]+bestaudio/best[height<=1080]/best'
            ydl_opts['merge_output_format'] = 'mp4'

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                for idx, url in enumerate(self.urls):
                    if self.is_cancelled: break
                    self.status_signal.emit(f"[{idx+1}/{len(self.urls)}] 준비 중...")
                    self.progress.emit(0)
                    ydl.download([url])
            
            if self.is_cancelled:
                self.error.emit("사용자에 의해 취소되었습니다.")
            else:
                self.finished.emit("모든 작업이 성공적으로 완료되었습니다!")
        except Exception as e:
            self.error.emit(str(e))

# =====================================================================
# 4. 메인 GUI 클래스
# =====================================================================
class App(QWidget):
    def __init__(self):
        super().__init__()
        self.settings = QSettings("MyStudio", "MediaDownloader")
        self.search_results = []
        self.current_page = 0
        self.ITEMS_PER_PAGE = 10
        self.is_updating_list = False 
        
        self.initUI()
        self.load_settings()

    def initUI(self):
        self.setWindowTitle('유튜브 마스터 다운로더 프로')
        self.resize(700, 850)
        main_layout = QVBoxLayout()

        # ---------- 1. 상단: 검색 및 목록 영역 ----------
        search_group = QGroupBox("유튜브 검색 및 다중 선택")
        search_layout = QVBoxLayout()
        
        row1 = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText('검색어를 입력하세요 (예: 파이썬 코딩)')
        self.search_input.returnPressed.connect(self.search_youtube)
        self.search_btn = QPushButton('검색')
        self.search_btn.clicked.connect(self.search_youtube)
        row1.addWidget(self.search_input)
        row1.addWidget(self.search_btn)
        
        row2 = QHBoxLayout()
        self.check_all_cb = QCheckBox("현재 페이지 전체 선택")
        self.check_all_cb.clicked.connect(self.toggle_check_all)
        row2.addWidget(self.check_all_cb)
        
        self.list_widget = QListWidget()
        self.list_widget.itemChanged.connect(self.on_item_checked)
        
        row3 = QHBoxLayout()
        self.prev_btn = QPushButton('< 이전')
        self.prev_btn.clicked.connect(self.page_prev)
        self.page_label = QLabel('0 / 0')
        self.page_label.setAlignment(Qt.AlignCenter)
        self.next_btn = QPushButton('다음 >')
        self.next_btn.clicked.connect(self.page_next)
        row3.addWidget(self.prev_btn)
        row3.addWidget(self.page_label)
        row3.addWidget(self.next_btn)

        search_layout.addLayout(row1)
        search_layout.addLayout(row2)
        search_layout.addWidget(self.list_widget)
        search_layout.addLayout(row3)
        search_group.setLayout(search_layout)
        main_layout.addWidget(search_group)

        # ---------- 2. 중단: 단일 URL 영역 ----------
        url_group = QGroupBox("단일 영상 직접 다운로드 (URL)")
        url_layout = QVBoxLayout()
        
        row4 = QHBoxLayout()
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText('정확한 URL을 입력하세요')
        self.info_btn = QPushButton('정보 확인')
        self.info_btn.clicked.connect(self.fetch_info)
        row4.addWidget(self.url_input)
        row4.addWidget(self.info_btn)
        
        self.thumb_label = QLabel('썸네일 미리보기')
        self.thumb_label.setAlignment(Qt.AlignCenter)
        self.thumb_label.setFixedSize(650, 180)
        self.thumb_label.setStyleSheet("border: 1px solid #ccc; background-color: #eee;")
        self.title_label = QLabel('제목: ')
        self.title_label.setWordWrap(True)
        
        url_layout.addLayout(row4)
        url_layout.addWidget(self.thumb_label)
        url_layout.addWidget(self.title_label)
        url_group.setLayout(url_layout)
        main_layout.addWidget(url_group)

        # ---------- 3. 하단: 저장 경로 및 다운로드 실행 ----------
        dl_group = QGroupBox("다운로드 설정 및 상태")
        dl_layout = QVBoxLayout()

        row5 = QHBoxLayout()
        self.path_label = QLabel('저장 위치: 없음')
        self.path_label.setStyleSheet("color: #333; font-weight: bold;")
        self.change_path_btn = QPushButton('폴더 변경')
        self.change_path_btn.clicked.connect(self.select_folder)
        row5.addWidget(self.path_label)
        row5.addWidget(self.change_path_btn)
        
        row6 = QHBoxLayout()
        self.dl_video_btn = QPushButton('🎬 선택된 영상 모두 다운로드 (MP4)')
        self.dl_video_btn.setStyleSheet("background-color: #e5f1fb;")
        self.dl_video_btn.clicked.connect(lambda: self.start_download(audio_only=False))
        
        self.dl_audio_btn = QPushButton('🎵 선택된 오디오 모두 다운로드 (MP3)')
        self.dl_audio_btn.setStyleSheet("background-color: #fce8e6;")
        self.dl_audio_btn.clicked.connect(lambda: self.start_download(audio_only=True))
        
        row6.addWidget(self.dl_video_btn)
        row6.addWidget(self.dl_audio_btn)

        self.progress_bar = QProgressBar()
        self.status_label = QLabel('대기 중...')
        self.status_label.setAlignment(Qt.AlignCenter)
        
        dl_layout.addLayout(row5)
        dl_layout.addLayout(row6)
        dl_layout.addWidget(self.progress_bar)
        dl_layout.addWidget(self.status_label)
        dl_group.setLayout(dl_layout)
        main_layout.addWidget(dl_group)

        self.setLayout(main_layout)

    def load_settings(self):
        saved_path = self.settings.value("save_path", "")
        if saved_path and os.path.exists(saved_path):
            self.save_directory = saved_path
            self.path_label.setText(f"저장 위치: {self.save_directory}")
        else:
            self.save_directory = ""

    def select_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "저장할 폴더 선택", self.save_directory)
        if folder:
            self.save_directory = folder
            self.path_label.setText(f"저장 위치: {self.save_directory}")
            self.settings.setValue("save_path", self.save_directory)

    def search_youtube(self):
        query = self.search_input.text().strip()
        if not query: return
        self.status_label.setText('검색 중입니다...')
        self.list_widget.clear()
        self.search_btn.setEnabled(False)
        
        self.search_worker = SearchWorker(query)
        self.search_worker.finished.connect(self.on_search_finished)
        self.search_worker.start()

    def on_search_finished(self, results):
        self.search_results = results
        self.current_page = 0
        self.update_list_ui()
        self.search_btn.setEnabled(True)
        self.status_label.setText(f"총 {len(results)}개의 결과를 찾았습니다.")

    def update_list_ui(self):
        self.is_updating_list = True
        self.list_widget.clear()
        
        start_idx = self.current_page * self.ITEMS_PER_PAGE
        end_idx = start_idx + self.ITEMS_PER_PAGE
        page_items = self.search_results[start_idx:end_idx]

        for i, item_data in enumerate(page_items):
            item = QListWidgetItem(item_data['title'])
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if item_data['checked'] else Qt.Unchecked)
            item.setData(Qt.UserRole, start_idx + i) 
            self.list_widget.addItem(item)
            
        total_pages = max(1, (len(self.search_results) + self.ITEMS_PER_PAGE - 1) // self.ITEMS_PER_PAGE)
        self.page_label.setText(f"{self.current_page + 1} / {total_pages}")
        
        self.prev_btn.setEnabled(self.current_page > 0)
        self.next_btn.setEnabled(self.current_page < total_pages - 1)
        self.check_all_cb.setChecked(False)
        self.is_updating_list = False

    def page_prev(self):
        if self.current_page > 0:
            self.current_page -= 1
            self.update_list_ui()

    def page_next(self):
        total_pages = (len(self.search_results) + self.ITEMS_PER_PAGE - 1) // self.ITEMS_PER_PAGE
        if self.current_page < total_pages - 1:
            self.current_page += 1
            self.update_list_ui()

    def toggle_check_all(self):
        is_checked = self.check_all_cb.isChecked()
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            item.setCheckState(Qt.Checked if is_checked else Qt.Unchecked)

    def on_item_checked(self, item):
        if self.is_updating_list: return
        real_idx = item.data(Qt.UserRole)
        self.search_results[real_idx]['checked'] = (item.checkState() == Qt.Checked)

    def fetch_info(self):
        url = self.url_input.text().strip()
        if not url: return
        self.thumb_label.setText('불러오는 중...')
        self.info_worker = InfoWorker(url)
        self.info_worker.finished.connect(self.on_info_fetched)
        self.info_worker.start()

    def on_info_fetched(self, result):
        self.title_label.setText(f"제목: {result['title']}")
        if result['thumbnail_data']:
            img = QImage()
            img.loadFromData(result['thumbnail_data'])
            self.thumb_label.setPixmap(QPixmap.fromImage(img).scaled(self.thumb_label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def start_download(self, audio_only):
        if not self.save_directory:
            QMessageBox.warning(self, "경고", "먼저 저장할 위치(폴더)를 선택해주세요!")
            self.select_folder()
            if not self.save_directory: return

        urls_to_download = [item['url'] for item in self.search_results if item['checked']]
        single_url = self.url_input.text().strip()
        
        if not urls_to_download and not single_url:
            QMessageBox.information(self, "안내", "체크된 영상이 없거나 입력된 URL이 없습니다.")
            return

        if single_url and single_url not in urls_to_download:
            urls_to_download.append(single_url)

        self.dl_video_btn.setEnabled(False)
        self.dl_audio_btn.setEnabled(False)
        self.progress_bar.setValue(0)
        
        type_str = "오디오(MP3)" if audio_only else "비디오(MP4)"
        self.status_label.setText(f"총 {len(urls_to_download)}개의 {type_str} 다운로드를 시작합니다...")

        self.dl_worker = DownloadWorker(urls_to_download, self.save_directory, audio_only)
        self.dl_worker.progress.connect(self.progress_bar.setValue)
        self.dl_worker.status_signal.connect(self.status_label.setText)
        self.dl_worker.finished.connect(self.on_dl_finished)
        self.dl_worker.error.connect(self.on_dl_error)
        self.dl_worker.start()

    def on_dl_finished(self, msg):
        QMessageBox.information(self, "완료", msg)
        self.reset_dl_ui()

    def on_dl_error(self, err):
        QMessageBox.critical(self, "오류", err)
        self.reset_dl_ui()

    def reset_dl_ui(self):
        self.dl_video_btn.setEnabled(True)
        self.dl_audio_btn.setEnabled(True)
        self.status_label.setText("대기 중...")

if __name__ == '__main__':
    app = QApplication(sys.argv)
    app.setStyle('Fusion')
    ex = App()
    ex.show()
    sys.exit(app.exec_())
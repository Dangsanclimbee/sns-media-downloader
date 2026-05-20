import sys
import os
import requests
import yt_dlp
from PyQt5.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout,
                             QLineEdit, QPushButton, QLabel, QMessageBox, QProgressBar, QFileDialog)
from PyQt5.QtGui import QPixmap, QImage
from PyQt5.QtCore import QThread, pyqtSignal, Qt

# =====================================================================
# 1. 미디어 정보 추출 백그라운드 워커
# =====================================================================
class InfoWorker(QThread):
    finished = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(self, url):
        super().__init__()
        self.url = url

    def run(self):
        ydl_opts = {
            'quiet': True, 
            'skip_download': True,
            'noplaylist': True,  # [개선 2] 재생목록 URL이 들어와도 첫 영상 단 한 개만 처리
            
            # [개선 3] 크롬 브라우저의 로그인 세션 쿠키를 가져와 제한된 영상 우회 시도
            # ※ 크롬이 없거나 에러가 나면 이 줄을 지우거나 'edge', 'firefox' 등으로 변경하세요.
           # 'cookiesfrombrowser': ('chrome',), 
        }
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(self.url, download=False)
                
                img_data = None
                if info.get('thumbnail'):
                    try:
                        resp = requests.get(info['thumbnail'], timeout=5)
                        if resp.status_code == 200:
                            img_data = resp.content
                    except:
                        pass
                        
                result = {
                    'title': info.get('title', '제목 없음'),
                    'view_count': info.get('view_count', None),
                    'like_count': info.get('like_count', None),
                    'comment_count': info.get('comment_count', None),
                    'thumbnail_data': img_data
                }
                self.finished.emit(result)
        except Exception as e:
            self.error.emit(str(e))


# =====================================================================
# 2. 미디어 고화질 다운로드 백그라운드 워커
# =====================================================================
class DownloadWorker(QThread):
    progress = pyqtSignal(int)
    status_signal = pyqtSignal(str)
    finished = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, url, save_path):
        super().__init__()
        self.url = url
        self.save_path = save_path
        self.is_cancelled = False  # [개선 4] 취소 여부 플래그

    def cancel(self):
        self.is_cancelled = True

    def hook(self, d):
        # [개선 4] 다운로드 도중 사용자가 취소 버튼을 누르면 예외를 터뜨려 즉시 다운로드 중단
        if self.is_cancelled:
            raise Exception("사용자가 다운로드를 취소했습니다.")
            
        if d['status'] == 'downloading':
            try:
                # 텍스트 파싱 대신 실제 다운로드된 용량(Byte) 기반 정밀 계산
                total_bytes = d.get('total_bytes') or d.get('total_bytes_estimate')
                if total_bytes:
                    downloaded_bytes = d.get('downloaded_bytes', 0)
                    percent = int((downloaded_bytes / total_bytes) * 100)
                    self.progress.emit(percent)
                
                # [개선 1] 현재 속도와 남은 시간을 실시간 파악하여 상태 메시지로 전송
                speed = d.get('_speed_str', '').strip()
                eta = d.get('_eta_str', '').strip()
                msg = f"다운로드 중... (속도: {speed} / 남은 시간: {eta})" if speed else "다운로드 중..."
                self.status_signal.emit(msg)
            except:
                pass
        elif d['status'] == 'finished':
            self.progress.emit(100)
            # [개선 1] 다운로드 완료 후 FFmpeg 병합 단계 안내 (프로그램 멈춤 오해 방지)
            self.status_signal.emit("다운로드 완료! FHD 비디오와 오디오를 합치는 중입니다 (FFmpeg)...")

    def run(self):
        ydl_opts = {
            # 1080p(Full HD) 이하의 최고 화질 선택 로직 (FHD 없으면 그 다음 고화질)
            'format': 'bestvideo[height<=1080]+bestaudio/best[height<=1080]/best',
            'merge_output_format': 'mp4',
            'outtmpl': os.path.join(self.save_path, '%(title)s.%(ext)s'),
            'progress_hooks': [self.hook],
            'quiet': True,
            'noplaylist': True,             # [개선 2] 재생목록 방지
            #'cookiesfrombrowser': ('chrome',), # [개선 3] 크롬 쿠키 연동
        }
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([self.url])
            
            if self.is_cancelled:
                return
            self.finished.emit("다운로드가 안전하게 완료되었습니다!")
        except Exception as e:
            if self.is_cancelled:
                self.error.emit("사용자에 의해 다운로드가 취소되었습니다.")
            else:
                self.error.emit(str(e))


# =====================================================================
# 3. 메인 GUI 애플리케이션 클래스
# =====================================================================
class App(QWidget):
    def __init__(self):
        super().__init__()
        self.initUI()

    def initUI(self):
        self.setWindowTitle('SNS 미디어 정보 추출 및 고화질 다운로더')
        self.resize(550, 520)

        layout = QVBoxLayout()

        # 1. URL 입력 및 검색 버튼
        url_layout = QHBoxLayout()
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText('유튜브 또는 인스타그램 URL을 입력하세요')
        self.search_btn = QPushButton('정보 가져오기')
        self.search_btn.clicked.connect(self.fetch_info)
        
        url_layout.addWidget(self.url_input)
        url_layout.addWidget(self.search_btn)
        layout.addLayout(url_layout)

        # 2. 썸네일 이미지 표시 영역
        self.thumb_label = QLabel('썸네일 이미지')
        self.thumb_label.setAlignment(Qt.AlignCenter)
        self.thumb_label.setFixedSize(520, 290)
        self.thumb_label.setStyleSheet("border: 1px solid #ccc; background-color: #f8f9fa; font-weight: bold; color: #666;")
        layout.addWidget(self.thumb_label)

        # 3. 메타데이터 텍스트 영역
        self.title_label = QLabel('제목: ')
        self.title_label.setWordWrap(True)
        self.title_label.setStyleSheet("font-weight: bold; font-size: 11pt;")
        
        self.view_label = QLabel('조회수: ')
        self.like_label = QLabel('좋아요: ')
        self.comment_label = QLabel('댓글수: ')
        
        layout.addWidget(self.title_label)
        layout.addWidget(self.view_label)
        layout.addWidget(self.like_label)
        layout.addWidget(self.comment_label)

        # 4. 프로그레스 바 및 [개선 1] 상태 메시지 라벨
        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        layout.addWidget(self.progress_bar)

        self.status_label = QLabel('대기 중...')
        self.status_label.setAlignment(Qt.AlignCenter)
        self.status_label.setStyleSheet("color: #0056b3; font-weight: bold;")
        layout.addWidget(self.status_label)

        # 5. 제어 버튼 (다운로드 / [개선 4] 다운로드 취소)
        btn_layout = QHBoxLayout()
        self.download_btn = QPushButton('비디오 다운로드')
        self.download_btn.setEnabled(False) 
        self.download_btn.clicked.connect(self.download_video)
        
        self.cancel_btn = QPushButton('다운로드 취소')
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel_download)
        
        btn_layout.addWidget(self.download_btn)
        btn_layout.addWidget(self.cancel_btn)
        layout.addLayout(btn_layout)

        self.setLayout(layout)

    def fetch_info(self):
        url = self.url_input.text().strip()
        if not url:
            QMessageBox.warning(self, '경고', 'URL을 입력해주세요.')
            return

        self.search_btn.setEnabled(False)
        self.download_btn.setEnabled(False)
        self.cancel_btn.setEnabled(False)
        self.thumb_label.setText('정보를 불러오는 중입니다...')
        self.status_label.setText('미디어 데이터 분석 중...')
        
        self.info_worker = InfoWorker(url)
        self.info_worker.finished.connect(self.on_info_fetched)
        self.info_worker.error.connect(self.on_info_error)
        self.info_worker.start()

    def on_info_fetched(self, result):
        self.title_label.setText(f"제목: {result['title']}")
        
        views = f"{result['view_count']:,}회" if result['view_count'] is not None else "정보 없음"
        likes = f"{result['like_count']:,}개" if result['like_count'] is not None else "정보 없음"
        comments = f"{result['comment_count']:,}개" if result['comment_count'] is not None else "정보 없음"
        
        self.view_label.setText(f"조회수: {views}")
        self.like_label.setText(f"좋아요: {likes}")
        self.comment_label.setText(f"댓글수: {comments}")

        if result['thumbnail_data']:
            img = QImage()
            img.loadFromData(result['thumbnail_data'])
            pixmap = QPixmap.fromImage(img)
            self.thumb_label.setPixmap(pixmap.scaled(self.thumb_label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.thumb_label.setText('썸네일 이미지를 로드할 수 없습니다.')

        self.search_btn.setEnabled(True)
        self.download_btn.setEnabled(True)
        self.status_label.setText('정보 로드 완료. 다운로드할 준비가 되었습니다.')

    def on_info_error(self, err):
        QMessageBox.critical(self, '에러 발생', f"정보를 가져오지 못했습니다.\n\n오류 내용:\n{err}")
        self.search_btn.setEnabled(True)
        self.thumb_label.setText('썸네일 이미지')
        self.status_label.setText('대기 중...')

    def download_video(self):
        url = self.url_input.text().strip()
        
        # 윈도우 파일 다이얼로그로 저장 경로 선택
        save_path = QFileDialog.getExistingDirectory(self, "영상을 저장할 폴더를 선택하세요")
        if not save_path:
            return

        self.search_btn.setEnabled(False)
        self.download_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.progress_bar.setValue(0)
        self.status_label.setText("다운로드 준비 중...")
        
        self.dl_worker = DownloadWorker(url, save_path)
        self.dl_worker.progress.connect(self.progress_bar.setValue)
        self.dl_worker.status_signal.connect(self.status_label.setText)
        self.dl_worker.finished.connect(self.on_download_finished)
        self.dl_worker.error.connect(self.on_error)
        self.dl_worker.start()

    def cancel_download(self):
        if hasattr(self, 'dl_worker') and self.dl_worker.isRunning():
            self.status_label.setText("사용자 취소 요청 중... 잠시만 기다려주세요.")
            self.dl_worker.cancel()
            self.cancel_btn.setEnabled(False)

    def on_download_finished(self, msg):
        QMessageBox.information(self, '완료', msg)
        self.reset_ui_state()

    def on_error(self, err):
        QMessageBox.critical(self, '알림', f"{err}")
        self.reset_ui_state()

    def reset_ui_state(self):
        self.search_btn.setEnabled(True)
        self.download_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.progress_bar.setValue(0)
        self.status_label.setText("대기 중...")


if __name__ == '__main__':
    app = QApplication(sys.argv)
    app.setStyle('Fusion') 
    ex = App()
    ex.show()
    sys.exit(app.exec_())
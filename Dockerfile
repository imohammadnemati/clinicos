# ============================================================
# Clinicos – Railway runtime and isolated test-runner image
# Google Gemini + Facial Analysis (MediaPipe, OpenCV, ReportLab)
# ============================================================

FROM python:3.11-slim

WORKDIR /app

# Runtime shared libraries for OpenCV/MediaPipe and DejaVu font for PDF reports.
# All Python dependencies used by CI are distributed as wheels; compilers are unnecessary.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    libsm6 \
    libxext6 \
    libxrender1 \
    libgomp1 \
    fonts-dejavu-core \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PYTHONUNBUFFERED=1
ENV OPENCV_IO_ENABLE_OPENEXR=0
ENV TF_CPP_MIN_LOG_LEVEL=2

EXPOSE 8080

CMD ["python", "bot.py"]

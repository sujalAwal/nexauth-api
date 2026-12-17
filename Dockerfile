FROM python:3.13-slim-bookworm

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    poppler-utils \
    build-essential \
    unixodbc-dev \
        libgl1 \
    libglib2.0-0 \
    curl \
    vim \
  && apt-get clean \
  && rm -rf /var/lib/apt/lists/*

# Install Python dependencies.
# rapidocr-onnxruntime pulls opencv-python (needs libGL); the headless variant
# is already installed, so drop the GUI build to keep the image slim.
COPY requirements.txt .
RUN pip install -r requirements.txt \
  && V=$(python -c "from importlib.metadata import version; print(version('opencv-contrib-python'))") \
  && pip uninstall -y opencv-python opencv-python-headless opencv-contrib-python opencv-contrib-python-headless \
  && pip install --no-deps "opencv-contrib-python==$V" \
  && python -c "import cv2; cv2.imdecode; print(cv2.__version__)"

# Create non-root user
RUN groupadd -g 1000 chatbot && useradd -u 1000 -g chatbot -d /app -m chatbot

# Copy application code
WORKDIR /app
COPY --chown=chatbot:chatbot . .


# Create necessary directories
RUN mkdir -p /app/logs /app/documents && \
    chown -R chatbot:chatbot /app

# Switch to non-root user
USER chatbot

# Expose port
EXPOSE 8010

# Default command
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8010"]
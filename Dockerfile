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
    curl \
    vim \
  && apt-get clean \
  && rm -rf /var/lib/apt/lists/*


# rapidocr-onnxruntime pulls opencv-python (needs libGL). Both variants share
# the cv2/ folder, so remove both and then reinstall only the headless one.
COPY requirements.txt .
RUN pip install -r requirements.txt \
  && pip uninstall -y opencv-python opencv-python-headless \
  && pip install --no-deps --force-reinstall "$(grep -i '^opencv-python-headless' requirements.txt)" \
  && python -c "import cv2; print(cv2.__version__); cv2.imdecode"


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
# Whisper (hearing) and Kokoro (voice) for the iPhone app.
FROM python:3.13-slim
WORKDIR /app

# Each model must match its checksum, or the build stops.
ADD --chmod=644 --checksum=sha256:7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5 https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx /models/
ADD --chmod=644 --checksum=sha256:6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.int8.onnx /models/
ADD --chmod=644 --checksum=sha256:bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin /models/
ADD --chmod=644 --checksum=sha256:f3bc3821e9fc76a27bae538e11ae5b677dcdd352b4600429ce7951d398569aeb https://huggingface.co/Systran/faster-whisper-base.en/resolve/3d3d5dee26484f91867d81cb899cfcf72b96be6c/config.json /models/whisper/
ADD --chmod=644 --checksum=sha256:2a166925539a16005f14ff328359f9b9adb9dc4fb631bb3b227526862e93e2ef https://huggingface.co/Systran/faster-whisper-base.en/resolve/3d3d5dee26484f91867d81cb899cfcf72b96be6c/model.bin /models/whisper/
ADD --chmod=644 --checksum=sha256:929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df https://huggingface.co/Systran/faster-whisper-base.en/resolve/3d3d5dee26484f91867d81cb899cfcf72b96be6c/tokenizer.json /models/whisper/
ADD --chmod=644 --checksum=sha256:ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf https://huggingface.co/Systran/faster-whisper-base.en/resolve/3d3d5dee26484f91867d81cb899cfcf72b96be6c/vocabulary.txt /models/whisper/
# ADD's chmod also covers the folders, which must be open to enter.
RUN chmod 755 /models /models/whisper

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY trial.py .
COPY app/ app/
COPY web/ web/
ENV PYTHONDONTWRITEBYTECODE=1
USER nobody
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s CMD ["python", "-c", "import os, http.client; host = os.environ.get('ALLOWED_HOSTS', 'localhost').split(',')[0].strip() or 'localhost'; conn = http.client.HTTPConnection('127.0.0.1', int(os.environ.get('PORT', '3200')), timeout=3); conn.request('GET', '/health', headers={'Host': host}); assert conn.getresponse().status == 200"]
CMD ["python", "-u", "-m", "app"]

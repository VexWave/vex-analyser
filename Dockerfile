FROM python:3.11-slim
COPY requirements.txt /tmp/
# essentia-tensorflow is pinned: newer builds ship no wheel for this Python.
RUN pip install --no-cache-dir -r /tmp/requirements.txt
ADD --chmod=755 https://essentia.upf.edu/models/feature-extractors/discogs-effnet/discogs-effnet-bs64-1.pb /models/
ENV TF_CPP_MIN_LOG_LEVEL=2
WORKDIR /app
COPY analyser.py .
# It decodes audio that users uploaded, so it gets no root.
USER nobody
CMD ["python", "analyser.py"]

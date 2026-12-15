# 3.14, not newer: essentia-tensorflow ships wheels for this Python only.
FROM python:3.14-slim
# essentia's wheel links libatomic without bundling it.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/
RUN pip install --no-cache-dir -r /tmp/requirements.txt
ADD --chmod=755 https://essentia.upf.edu/models/feature-extractors/discogs-effnet/discogs-effnet-bs64-1.pb /models/
ENV TF_CPP_MIN_LOG_LEVEL=2
WORKDIR /app
COPY analyser.py .
# It decodes audio that users uploaded, so it gets no root.
USER nobody
CMD ["python", "analyser.py"]

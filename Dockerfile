FROM python:3.12-slim
# FFmpeg renders video/audio exports; the fonts back titles and text layers.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg fonts-liberation fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /srv/frameforge
COPY pyproject.toml ./
COPY app ./app
COPY alembic.ini ./
COPY migrations ./migrations
RUN pip install --no-cache-dir '.[postgres]'
ENV DATABASE_URL=postgresql+psycopg://frameforge:frameforge@db:5432/frameforge
ENV MEDIA_ROOT=/srv/frameforge/media
ENV RENDER_ROOT=/srv/frameforge/renders
VOLUME ["/srv/frameforge/media", "/srv/frameforge/renders"]
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

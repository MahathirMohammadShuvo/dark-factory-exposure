FROM python:3.12-slim

# Standard library only: nothing to install, nothing fetched at run time.
WORKDIR /app
COPY exposure ./exposure
RUN python -m compileall -q exposure && mkdir /data

# The journal. A volume keeps it across restarts and off the copy-on-write layer.
VOLUME /data
ENV DATA_DIR=/data PORT=8080 PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "-m", "exposure"]

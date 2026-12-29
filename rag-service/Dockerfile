# The source comes from the same pinned image as the stockpulse app. Change both together, then rebuild.
FROM odoo:19.0@sha256:ecba90513ed3f4e79e062abd52ce049391a958c2a243084ef12aec2a1d2876e2 AS odoo

FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# The index is part of the image: built once, rebuilt only when these two files or the Odoo image change.
COPY chunking.py build_index.py ./
RUN --mount=type=bind,from=odoo,source=/usr/lib/python3/dist-packages/odoo/addons,target=/odoo-addons \
    python -u build_index.py /odoo-addons
COPY search.py server.py ./
USER nobody
CMD ["python", "-u", "server.py"]

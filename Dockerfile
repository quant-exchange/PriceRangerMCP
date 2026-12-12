# PriceRanger Model Lab in one image: the open-source Lab, its examples and starter scripts, and a Python
# research stack (NumPy, pandas, SciPy, scikit-learn, XGBoost, LightGBM, PyTorch CPU, statsmodels, arch,
# matplotlib, JupyterLab). Nothing private is in it, and no token is ever baked in: pass yours at run time.
#
# Straight from GitHub (no clone needed):
#   docker build -t priceranger-lab https://github.com/quant-exchange/PriceRangerMCP.git#main
#   docker run --rm -it -p 127.0.0.1:8765:8765 priceranger-lab demo
#
# From a clone, with docker compose:   docker compose run --rm --service-ports lab demo
# See README.md, "Run the Lab in Docker", for member tokens, updates and every command.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/home/lab \
    MPLCONFIGDIR=/home/lab/.cache/matplotlib

# git for updates, tini so Ctrl+C and `docker stop` reach the Lab, libgomp1 for XGBoost and LightGBM.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates tini libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# PyTorch from its CPU-only index: a few hundred MB instead of several GB of CUDA libraries.
RUN pip install --index-url https://download.pytorch.org/whl/cpu "torch>=2.5,<3"
COPY requirements.txt requirements-lab.txt /tmp/requirements/
RUN pip install -r /tmp/requirements/requirements-lab.txt -r /tmp/requirements/requirements.txt

# The Lab as shipped. The entrypoint copies it into an empty /workspace on first run; a mounted clone keeps its own.
COPY . /opt/priceranger-lab
# The standalone starter models and band grader are public downloads on priceranger.ai rather than repository files:
# fetch any the build context lacks. Change LAB_REFRESH to fetch the latest without reinstalling the stack above.
ARG LAB_DOWNLOADS=https://priceranger.ai/downloads
ARG LAB_REFRESH=0
RUN cd /opt/priceranger-lab && python -c "import pathlib, sys, urllib.request; \
[pathlib.Path(n).write_bytes(urllib.request.urlopen(sys.argv[1] + '/' + n, timeout=60).read()) \
 for n in ('starter_tree_model.py', 'starter_neural_model.py', 'priceranger_band_check.py') \
 if not pathlib.Path(n).exists()]" "$LAB_DOWNLOADS" \
    && ls starter_tree_model.py starter_neural_model.py priceranger_band_check.py
# A fingerprint of the shipped files: a workspace this image seeded is refreshed when a newer image starts.
# Any user id works (compose runs as yours, so files in a mounted clone stay yours).
RUN cd /opt/priceranger-lab && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-16 > .lab-build \
    && chmod +x /opt/priceranger-lab/docker-entrypoint.sh \
    && mkdir -p /workspace /home/lab/.cache \
    && chmod 1777 /workspace /home/lab /home/lab/.cache

WORKDIR /workspace
USER 1000:1000
EXPOSE 8765 8888
ENTRYPOINT ["tini", "--", "/opt/priceranger-lab/docker-entrypoint.sh"]
CMD ["help"]

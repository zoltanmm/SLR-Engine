# git, gh, uv, python3 (3.11, as in CI), Claude Code (the review operator, see AGENT.md) and the
# non-root user `dev` come from dev-base. Build it first: ~/projects/dev-images/build.sh
FROM dev-base:bookworm

# The HF cache volume mounts here; made now so that it is owned by dev, not root.
RUN mkdir -p /home/dev/.cache/huggingface \
    && uv venv /home/dev/venv
ENV VIRTUAL_ENV=/home/dev/venv
ENV PATH=/home/dev/venv/bin:$PATH
# login shells reset PATH
RUN printf '\nexport PATH="/home/dev/venv/bin:$PATH"\n' >> /home/dev/.profile

# CPU-only torch first, so that sentence-transformers does not pull in the CUDA wheels.
RUN uv pip install --no-cache torch --index-url https://download.pytorch.org/whl/cpu

# requirements.txt plus the optional extras: PDF conversion (stage 07), seed PDFs,
# vocabulary and relevance scoring (stages 00c and 02), and scripts/generate_flow_png.py.
COPY requirements.txt /tmp/requirements.txt
RUN uv pip install --no-cache -r /tmp/requirements.txt \
        'markitdown[pdf]' pypdf pdfminer.six keybert sentence-transformers matplotlib

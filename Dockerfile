# The SRE agent as a container. It needs the Docker socket (to read and act on
# the demo's containers, which the gateway code limits to the sre-demo project)
# and the demo's network (to reach Prometheus and the gateway). Ollama stays on
# the host, where it can use the GPU.
#
#   docker build -t sre-agent .
#   docker run --rm -it --network sre-demo_default \
#     -v /var/run/docker.sock:/var/run/docker.sock -v "$PWD/runs:/app/runs" \
#     -e SRE_AGENT_OLLAMA_URL=http://host.docker.internal:11434 \
#     --add-host host.docker.internal:host-gateway \
#     sre-agent respond
FROM python:3.11-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY agent/ agent/
COPY baseline/ baseline/
COPY eval/ eval/
COPY injector/ injector/
COPY demo/common/ demo/common/
RUN pip install --no-cache-dir -e .
ENV PYTHONUNBUFFERED=1 \
    SRE_AGENT_PROMETHEUS_URL=http://prometheus:9090 \
    SRE_AGENT_GATEWAY_URL=http://gateway:8000
ENTRYPOINT ["python", "-m", "agent"]
CMD ["check"]

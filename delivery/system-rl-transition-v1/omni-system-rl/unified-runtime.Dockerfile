# Supply full local image IDs or immutable repository digests. Keep the trainer
# runtime and the already qualified serving sampler; install no dependencies.
ARG TRAINING_IMAGE
ARG SERVING_IMAGE
FROM ${SERVING_IMAGE} AS serving
FROM ${TRAINING_IMAGE}
ARG TRAINING_IMAGE
ARG SERVING_IMAGE
ARG SERVING_SAMPLER_SHA256
COPY --from=serving /vllm-workspace/vllm/vllm/v1/sample/thinking_budget_state.py /vllm-workspace/vllm/vllm/v1/sample/thinking_budget_state.py
RUN test -n "$SERVING_SAMPLER_SHA256" && \
    printf '%s  %s\n' "$SERVING_SAMPLER_SHA256" /vllm-workspace/vllm/vllm/v1/sample/thinking_budget_state.py | sha256sum -c -
LABEL org.opencontainers.image.title="Omni system RL unified runtime" \
      io.omni.runtime.training-parent="${TRAINING_IMAGE}" \
      io.omni.runtime.serving-parent="${SERVING_IMAGE}" \
      io.omni.runtime.serving-sampler-sha256="${SERVING_SAMPLER_SHA256}"

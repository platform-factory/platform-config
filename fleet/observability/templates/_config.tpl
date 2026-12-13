{{- define "observability.config" -}}
extensions:
  health_check:
    endpoint: 0.0.0.0:13133
receivers:
  otlp:
    protocols:
      grpc:
        endpoint: 0.0.0.0:4317
        max_recv_msg_size_mib: 2
      http:
        endpoint: 0.0.0.0:4318
        max_request_body_size: 2097152
processors:
  memory_limiter:
    check_interval: 1s
    limit_mib: 144
    spike_limit_mib: 32
exporters:
  {{- if .Values.export }}
  otlp_http:
    endpoint: https://{{ .Values.export.host }}
    headers:
      Authorization: "${env:OTLP_AUTHORIZATION}"
    timeout: 5s
    sending_queue:
      enabled: true
      num_consumers: 1
      sizer: bytes
      queue_size: 4194304
      batch:
        min_size: 65536
        max_size: 524288
        flush_timeout: 1s
    retry_on_failure:
      max_elapsed_time: 30s
  {{- else }}
  debug:
    verbosity: basic
  {{- end }}
service:
  extensions: [health_check]
  pipelines:
    {{- range list "metrics" "logs" "traces" }}
    {{ . }}:
      receivers: [otlp]
      processors: [memory_limiter]
      exporters: [{{ if $.Values.export }}otlp_http{{ else }}debug{{ end }}]
    {{- end }}
{{- end }}

{{- define "observability.secure" -}}
extensions:
  health_check:
    endpoint: 0.0.0.0:13133
receivers:
  otlp:
    protocols:
      grpc:
        endpoint: 0.0.0.0:4317
        max_recv_msg_size_mib: 2
        tls: &ingress
          cert_file: /certs/tls.crt
          key_file: /certs/tls.key
          client_ca_file: /certs/client-ca.crt
          min_version: "1.2"
      http:
        endpoint: 0.0.0.0:4318
        max_request_body_size: 2097152
        tls: *ingress
processors:
  memory_limiter:
    check_interval: 1s
    limit_mib: 144
    spike_limit_mib: 32
  transform:
    error_mode: propagate
    {{- range $signal, $signalConfig := .destinations }}
    {{ trimSuffix "s" $signal }}_statements:
      - statements:
        - 'keep_keys(resource.attributes, [])'
        - 'set(resource.attributes["service.name"], "{{ $.workload }}")'
        - 'set(resource.attributes["k8s.namespace.name"], "{{ $.domain }}")'
        - 'set(resource.attributes["pf.owner.group"], "{{ $.ownerGroup }}")'
        - 'set(resource.attributes["deployment.environment.name"], "{{ $.environment }}")'
      - statements:
        {{- if eq $signal "metrics" }}
        - 'keep_keys(datapoint.attributes, ["http.request.method", "http.response.status_code"])'
        {{- else if eq $signal "logs" }}
        - 'keep_keys(log.attributes, [])'
        - 'set(log.body, "[redacted]")'
        {{- else }}
        - 'keep_keys(span.attributes, ["http.request.method", "http.response.status_code"])'
        - 'set(span.name, "request")'
        - 'set(span.status.message, "")'
        {{- end }}
    {{- end }}
exporters:
  {{- range $signal, $destination := .destinations }}
  otlp_http/{{ $signal }}:
    endpoint: https://{{ $destination.host }}
    tls:
      ca_file: /certs/export-ca.crt
      min_version: "1.2"
    headers:
      Authorization: "${env:OTLP_{{ upper $signal }}_AUTH}"
    timeout: 5s
    sending_queue:
      enabled: true
      num_consumers: 1
      sizer: bytes
      queue_size: 4194304
    retry_on_failure:
      max_elapsed_time: 30s
  {{- end }}
service:
  extensions: [health_check]
  pipelines:
    {{- range $signal, $destination := .destinations }}
    {{ $signal }}:
      receivers: [otlp]
      processors: [memory_limiter, transform]
      exporters: [otlp_http/{{ $signal }}]
    {{- end }}
{{- end }}

{{/* The way to Loki and Mimir, and to the names (DNS) they are found by. */}}
{{- define "tools.toStores" -}}
- to:
    - namespaceSelector:
        matchLabels: {kubernetes.io/metadata.name: kube-system}
      podSelector:
        matchExpressions:
          - {key: k8s-app, operator: In, values: [kube-dns, node-local-dns]}
  ports:
    - {protocol: UDP, port: 53}
    - {protocol: TCP, port: 53}
- to:
    - namespaceSelector:
        matchLabels: {kubernetes.io/metadata.name: observe}
      podSelector:
        matchExpressions:
          - {key: app.kubernetes.io/name, operator: In, values: [loki, mimir]}
  ports:
    - {protocol: TCP, port: 3100}
    - {protocol: TCP, port: 8080}
{{- end -}}

{{/* The collector and the receiver are the same program. The argument is the identity it runs as. */}}
{{- define "tools.onlyCollector" -}}
variables.pod.serviceAccountName == "{{ . }}" &&
variables.pod.containers.size() == 1 &&
(!has(variables.pod.initContainers) || variables.pod.initContainers.size() == 0) &&
(!has(variables.pod.ephemeralContainers) || variables.pod.ephemeralContainers.size() == 0) &&
variables.pod.containers[0].image.startsWith("ghcr.io/open-telemetry/opentelemetry-collector-releases/opentelemetry-collector-k8s:") &&
variables.pod.containers[0].image.matches("^[^@]+@sha256:[0-9a-f]{64}$")
{{- end -}}

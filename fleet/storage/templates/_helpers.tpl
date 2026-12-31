{{/* A workload's name in the cluster, as fleet/service makes it. Arguments: service, workload. */}}
{{- define "storage.workload" -}}
{{- ternary .service (printf "%s--%s" .service .workload) (eq .service .workload) -}}
{{- end -}}

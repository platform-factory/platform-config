{{/* Every input affecting membership comes from the platform-controlled root. */}}
{{- define "development.validate" -}}
  {{- $projects := dict -}}
  {{- $domains := dict -}}
  {{- range .Values.approvedDomains -}}
    {{- if empty $.Values.platformProjectId }}{{ fail "a provisioned domain requires platformProjectId" }}{{ end -}}
    {{- if or (hasPrefix "kube-" .name) (hasPrefix "gke-" .name) (hasPrefix "cnrm-" .name)
              (hasPrefix "istio-" .name) (hasPrefix "platform-" .name)
              (has .name (list "argocd" "default" "environments" "kyverno" "gateways" "edge" "monitoring" "observability" "configconnector-operator-system" "cert-manager")) -}}
      {{- fail (printf "reserved namespace %s" .name) -}}
    {{- end -}}
    {{- if hasKey $domains .name }}{{ fail "duplicate domain" }}{{ end -}}
    {{- if or (eq $.Values.platformProjectId .projectId) (hasKey $projects .projectId) -}}
      {{- fail "each domain requires a distinct resource project" -}}
    {{- end -}}
    {{- $_ := set $projects .projectId .name -}}
    {{- $_ := set $domains .name .projectId -}}
  {{- end -}}
  {{- range .Values.releases -}}
    {{- if not (hasKey $domains .domain) }}{{ fail "release has no approved domain" }}{{ end -}}
    {{- $expected := printf "%s@%s.iam.gserviceaccount.com" .name (get $domains .domain) -}}
    {{- if and .serviceAccountEmail (ne .serviceAccountEmail $expected) -}}
      {{- fail "cloud service account must belong to the workload in the domain project" -}}
    {{- end -}}
  {{- end -}}
{{- end -}}

{{- define "development.labels" -}}
platform.thecloudgeek.io/domain: {{ . | quote }}
platform.thecloudgeek.io/environment: development
{{- end -}}

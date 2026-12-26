{{/* Every input affecting membership comes from the platform-controlled root. */}}
{{- define "development.validate" -}}
  {{- $env := .Values.environment -}}
  {{- if ne $env (default "development" .Values.releaseEnvironment) -}}
    {{- fail "select the release file matching the management environment" -}}
  {{- end -}}
  {{- if and (or .Values.platformProjectId .Values.controllers .Values.releases) (empty .Values.gitOwner) -}}
    {{- fail "management must supply the adopter gitOwner for a provisioned environment" -}}
  {{- end -}}
  {{- if and .Values.controllers (or .Values.controllerRevision (ne .Values.controllers.environment $env) (empty .Values.platformProjectId)) -}}
    {{- fail "controller pins require a matching provisioned environment and an empty legacy pin" -}}
  {{- end -}}
  {{- if and .Values.publicRoutes (or (ne $env "production") (empty .Values.platformProjectId)) -}}
    {{- fail "only a provisioned production environment serves public routes" -}}
  {{- end -}}
  {{- $suffix := printf "-%s-platform" (include "fleet.overlay" .) -}}
  {{- if and .Values.platformProjectId (not (hasSuffix $suffix .Values.platformProjectId)) -}}
    {{- fail "platform project does not match the selected environment" -}}
  {{- end -}}
  {{- $prefix := trimSuffix "platform" .Values.platformProjectId -}}
  {{- $projects := dict -}}
  {{- $domains := dict -}}
  {{- $bindings := dict -}}
  {{- $boundIDs := dict -}}
  {{- $pins := dict -}}
  {{- range .Values.approvedDomains -}}
    {{- if empty $.Values.platformProjectId }}{{ fail "a provisioned domain requires platformProjectId" }}{{ end -}}
    {{- if or (hasPrefix "kube-" .name) (hasPrefix "gke-" .name) (hasPrefix "cnrm-" .name)
              (hasPrefix "istio-" .name) (hasPrefix "kgateway-" .name) (hasPrefix "platform-" .name)
              (has .name (list "argocd" "default" "environments" "kyverno" "gateways" "edge" "monitoring" "observability" "configconnector-operator-system" "cert-manager")) -}}
      {{- fail (printf "reserved namespace %s" .name) -}}
    {{- end -}}
    {{- if hasKey $domains .name }}{{ fail "duplicate domain" }}{{ end -}}
    {{- if ne .projectId (printf "%s%s" $prefix .name) -}}
      {{- fail "domain project must match the environment and domain" -}}
    {{- end -}}
    {{- if or (eq $.Values.platformProjectId .projectId) (hasKey $projects .projectId) -}}
      {{- fail "each domain requires a distinct resource project" -}}
    {{- end -}}
    {{- $_ := set $projects .projectId .name -}}
    {{- $_ := set $domains .name .projectId -}}
    {{- $name := .name -}}
    {{- range .bindings -}}
      {{- if or (hasKey $bindings .name) (hasKey $boundIDs .repositoryId) (ne .repository (printf "%s/%s" $.Values.gitOwner .name)) -}}
        {{- fail "conflicting workload binding" -}}
      {{- end -}}
      {{- $workload := .name -}}
      {{- range .secretNames -}}
        {{- if or (empty $.Values.controllers) (not (has . (list (printf "%s-app" $workload) (printf "%s-otlp" $workload)))) -}}
          {{- fail "secret delivery requires a pinned controller and workload assignment" -}}
        {{- end -}}
      {{- end -}}
      {{- $_ := set $bindings .name (list $name .repositoryId .profile) -}}
      {{- $_ := set $boundIDs .repositoryId true -}}
      {{- $_ := set $pins .registryRevision true -}}
    {{- end -}}
  {{- end -}}
  {{- if gt (len $pins) 1 }}{{ fail "mixed registry revisions" }}{{ end -}}
  {{- $workloads := dict -}}
  {{- $repositoryIds := dict -}}
  {{- $applications := dict -}}
  {{- range .Values.releases -}}
    {{- if ne $env (default "development" .environment) -}}
      {{- fail "release belongs to a different environment" -}}
    {{- end -}}
    {{- if not (hasKey $domains .domain) }}{{ fail "release has no approved domain" }}{{ end -}}
    {{- if not (deepEqual (get $bindings .name) (list .domain .repositoryId (default "http" .profile))) -}}
      {{- fail "release does not match registration" -}}
    {{- end -}}
    {{- $app := printf "%s-%s" .domain .name -}}
    {{- if or (hasPrefix "pf-otel-" $app) (gt (len $app) 63) (hasKey $applications $app) (has $app (list "dev-observability-bootstrap" "dev-secrets-bootstrap" "dev-sealed-secrets" "staging-observability-bootstrap" "staging-secrets-bootstrap" "staging-sealed-secrets" "prod-observability-bootstrap" "prod-secrets-bootstrap" "prod-sealed-secrets" "workload-root")) -}}
      {{- fail "invalid or conflicting Argo CD application name" -}}
    {{- end -}}
    {{- if or (eq .name "default") (eq .name .domain) (hasKey $workloads .name) (hasKey $repositoryIds .repositoryId) -}}
      {{- fail "each workload requires a unique name and repository identity" -}}
    {{- end -}}
    {{- if ne (base (first (splitList "@" .image))) .name -}}
      {{- fail "image repository must match workload name" -}}
    {{- end -}}
    {{- $_ := set $applications $app true -}}
    {{- $_ := set $workloads .name true -}}
    {{- $_ := set $repositoryIds .repositoryId true -}}
    {{- $expected := printf "%s@%s.iam.gserviceaccount.com" .name (get $domains .domain) -}}
    {{- if and .serviceAccountEmail (ne .serviceAccountEmail $expected) -}}
      {{- fail "cloud service account must belong to the workload in the domain project" -}}
    {{- end -}}
  {{- end -}}
{{- end -}}

{{- define "fleet.overlay" -}}
{{- get (dict "development" "dev" "staging" "staging" "production" "prod") .Values.environment -}}
{{- end -}}

{{- define "fleet.labels" -}}
platform.thecloudgeek.io/domain: {{ .domain | quote }}
platform.thecloudgeek.io/environment: {{ .environment }}
{{- end -}}

{{/*
A release pinned to a digest must match it exactly. A release that follows main
may run any release tag from its own image repository.
*/}}
{{- define "fleet.approvedImage" -}}
{{- $approved := printf "variables.images[%s]" . -}}
{{- $image := "variables.pod.containers[0].image" -}}
({{ $approved }}.contains("@") ? {{ $image }} == {{ $approved }} :
  {{ $image }}.startsWith({{ $approved }} + ":") &&
  {{ $image }}.matches("^[^:@]+:[0-9a-f]{12}-[0-9]{8}T[0-9]{6}Z$"))
{{- end -}}

{{- define "fleet.stateless" -}}
- expression: >-
    has(variables.pod.automountServiceAccountToken) && !variables.pod.automountServiceAccountToken &&
    (!has(variables.pod.volumes) || variables.pod.volumes.size() == 0) &&
    (!has(variables.pod.initContainers) || variables.pod.initContainers.size() == 0) &&
    variables.pod.containers.all(c,
      (!has(c.envFrom) || c.envFrom.size() == 0) &&
      (!has(c.env) || c.env.all(e, !has(e.valueFrom))))
  message: The stateless pilot does not mount credentials or load values from sibling resources.
{{- end -}}

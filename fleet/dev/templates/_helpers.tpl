{{/* Every input affecting membership comes from the platform-controlled root. */}}
{{- define "development.validate" -}}
  {{- $env := .Values.environment -}}
  {{- if ne $env (default "development" .Values.releaseEnvironment) -}}
    {{- fail "select the release file matching the management environment" -}}
  {{- end -}}
  {{- if and (or .Values.platformProjectId .Values.controllers) (empty .Values.gitOwner) -}}
    {{- fail "management must supply the adopter gitOwner for a provisioned environment" -}}
  {{- end -}}
  {{- if and .Values.controllers (or .Values.controllerRevision (ne .Values.controllers.environment $env) (empty .Values.platformProjectId)) -}}
    {{- fail "controller pins require a matching provisioned environment and an empty legacy pin" -}}
  {{- end -}}
  {{- $overlay := include "fleet.overlay" . -}}
  {{- $folders := list -}}
  {{- range .Values.environments -}}
    {{- if has .folder $folders }}{{ fail (printf "two environments use the folder %s" .folder) }}{{ end -}}
    {{- $folders = append $folders .folder -}}
  {{- end -}}
  {{- range $path, $stages := .Values.paths -}}
    {{- range $stages -}}
      {{- if not (hasKey $.Values.environments .) -}}
        {{- fail (printf "%s names %s, which is not in environments" $path .) -}}
      {{- end -}}
    {{- end -}}
  {{- end -}}
  {{- if and .Values.publicRoutes (or (not (get .Values.environments $env).production) (empty .Values.platformProjectId)) -}}
    {{- fail "only a provisioned production environment serves public routes" -}}
  {{- end -}}
  {{- $suffix := printf "-%s-platform" $overlay -}}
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
              (has .name (list "argocd" "default" "environments" "kyverno" "gateways" "edge" "monitoring" "observability" "configconnector-operator-system" "cert-manager" "scripts" "tests")) -}}
      {{- fail (printf "reserved namespace %s" .name) -}}
    {{- end -}}
    {{- $domain := .name -}}
    {{- range concat (list "dev" "staging" "prod" "workload" "pf" "edge" "service") $folders | uniq -}}
      {{- if or (eq $domain .) (hasPrefix (printf "%s-" .) $domain) -}}
        {{- fail (printf "domain %s could take the name of a platform Application" $domain) -}}
      {{- end -}}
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
{{- end -}}

{{/* The folder of this cluster's environment, such as dev. */}}
{{- define "fleet.overlay" -}}
{{- if not (hasKey .Values.environments .Values.environment) -}}
  {{- fail (printf "%s is not in environments" .Values.environment) -}}
{{- end -}}
{{- (get .Values.environments .Values.environment).folder -}}
{{- end -}}

{{- define "fleet.labels" -}}
platform.thecloudgeek.io/domain: {{ .domain | quote }}
platform.thecloudgeek.io/environment: {{ .environment }}
{{- end -}}

{{/*
The one image rule: <workloadRegistry>/<the service that owns the workload>. The
argument is the expression that gives the workload's name in the cluster. That is the
service's own name, or <service>--<workload>. No service or workload may have "--" in
its name, so the part before it is always the service. "default" is refused because
every namespace has a ServiceAccount of that name without anyone registering it.

A web service or worker names a release tag, so people can read what is running, and
then the image's digest. The cluster pulls by the digest, so a different image behind
the same tag cannot start. The tag is only a label: nothing here checks that the two
name the same image.
*/}}
{{- define "fleet.taggedImage" -}}
{{- $image := "variables.pod.containers[0].image" -}}
{{ . }} != "default" &&
{{ $image }}.startsWith(variables.registry + "/" + {{ . }}.split("--")[0] + ":") &&
{{ $image }}.matches("^[^:@]+:[0-9a-f]{12}-[0-9]{8}T[0-9]{6}Z@sha256:[0-9a-f]{64}$")
{{- end -}}

{{/* A job names one exact image, so a retry or a later run uses the same code. */}}
{{- define "fleet.pinnedImage" -}}
{{- $image := "variables.pod.containers[0].image" -}}
{{ . }} != "default" &&
{{ $image }}.startsWith(variables.registry + "/" + {{ . }}.split("--")[0] + "@") &&
{{ $image }}.matches("^[^:@]+@sha256:[0-9a-f]{64}$")
{{- end -}}

{{/*
Argo CD writes the name of the Application that makes an object onto the object, over
anything its repository says. Only a workload's own Application, <domain>-<name>, may
make that workload's objects. Without this rule, one service's repository could run
another service's image as that service, and a web service could run as the account of
its own database migration. The argument is the domain.
*/}}
{{- define "fleet.ownApplication" -}}
has(object.metadata.annotations) &&
"argocd.argoproj.io/tracking-id" in object.metadata.annotations &&
object.metadata.annotations["argocd.argoproj.io/tracking-id"].startsWith("{{ . }}-" + object.metadata.name + ":")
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

{{/* The services of one domain that may have a disk, as a JSON list. */}}
{{- define "fleet.disks" -}}
{{- $names := list -}}
{{- range $name, $may := get (.root.Values.allowances | default dict) .domain | default dict -}}
  {{- if $may.disk }}{{ $names = append $names $name }}{{ end -}}
{{- end -}}
{{- $names | toJson -}}
{{- end -}}

{{/*
The services of one domain that may have a secret in this environment, as a JSON list. The list is
under "security" and not under "allowances", because every environment reads values.yaml: what allows
a service a secret in development must not allow it one in production. Without the controller nothing
could open a secret, so until the environment has it, the list changes no rule.
*/}}
{{- define "fleet.secrets" -}}
{{- $names := list -}}
{{- $security := get (.root.Values.security | default dict) .root.Values.environment | default dict -}}
{{- if $security.sealedSecrets -}}
  {{- $prefix := printf "%s/" .domain -}}
  {{- range $security.secrets -}}
    {{- if hasPrefix $prefix . }}{{ $names = append $names (trimPrefix $prefix .) }}{{ end -}}
  {{- end -}}
{{- end -}}
{{- $names | toJson -}}
{{- end -}}

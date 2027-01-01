{{- define "fleet.credentials" -}}
{{- if not . }}
{{- include "fleet.stateless" . }}
{{- else }}
- expression: >-
    has(variables.pod.automountServiceAccountToken) && !variables.pod.automountServiceAccountToken &&
    (!has(variables.pod.imagePullSecrets) || variables.pod.imagePullSecrets.size() == 0) &&
    (!has(variables.pod.initContainers) || variables.pod.initContainers.size() == 0) &&
    (!has(variables.pod.ephemeralContainers) || variables.pod.ephemeralContainers.size() == 0) &&
    variables.pod.containers.all(c, (!has(c.envFrom) || c.envFrom.size() == 0) &&
      (!has(c.env) || c.env.all(e, !has(e.valueFrom))))
  message: Only assigned secret volumes are supported.
- expression: >-
    (variables.pod.serviceAccountName in {{ keys . | sortAlpha | toJson }}) ?
    (has(variables.pod.volumes) &&
      variables.pod.volumes.size() == {{ . | toJson }}[variables.pod.serviceAccountName].size() &&
      variables.pod.volumes.all(v,
        v.name in {{ . | toJson }}[variables.pod.serviceAccountName] &&
        has(v.secret) && v.name == v.secret.secretName &&
        (!has(v.secret.optional) || !v.secret.optional) &&
        !has(v.secret.items) && v.secret.defaultMode == 292) &&
      variables.pod.containers.all(c, has(c.volumeMounts) &&
        c.volumeMounts.size() == variables.pod.volumes.size() &&
        c.volumeMounts.all(m, m.readOnly && !has(m.subPath) && !has(m.subPathExpr) &&
          !has(m.mountPropagation) &&
          m.name in {{ . | toJson }}[variables.pod.serviceAccountName] &&
          ((m.name.endsWith("-app") && m.mountPath == "/var/run/pf-app") ||
           (m.name.endsWith("-otlp") && m.mountPath == "/var/run/pf-otlp"))))) :
    ((!has(variables.pod.volumes) || variables.pod.volumes.size() == 0) &&
      variables.pod.containers.all(c, !has(c.volumeMounts) || c.volumeMounts.size() == 0))
  message: Mount only approved application credentials, read-only, in their assigned locations.
{{- end }}
{{- end -}}

{{/*
For a domain with disks. "services" may have one. "name" is the expression that gives the workload's name.
"pod" is set for a pod itself, which has no number of copies.
*/}}
{{- define "fleet.ownDisk" -}}
- expression: >-
    has(variables.pod.automountServiceAccountToken) && !variables.pod.automountServiceAccountToken &&
    (!has(variables.pod.initContainers) || variables.pod.initContainers.size() == 0) &&
    (!has(variables.pod.ephemeralContainers) || variables.pod.ephemeralContainers.size() == 0) &&
    variables.pod.containers.all(c,
      (!has(c.envFrom) || c.envFrom.size() == 0) &&
      (!has(c.env) || c.env.all(e, !has(e.valueFrom))) &&
      (!has(c.volumeDevices) || c.volumeDevices.size() == 0))
  message: No credentials and no values from sibling resources.
- expression: >-
    ((!has(variables.pod.volumes) || variables.pod.volumes.size() == 0) ||
     ({{ .name }}.split("--")[0] in {{ .services | toJson }} &&
      variables.pod.volumes.size() == 1 &&
      variables.pod.volumes.all(v, has(v.persistentVolumeClaim) &&
        v.persistentVolumeClaim.claimName == {{ .name }}) &&
      variables.pod.containers.all(c, !has(c.volumeMounts) || c.volumeMounts.all(m,
        m.mountPath == "/data" && !has(m.subPath) && !has(m.subPathExpr) && !has(m.mountPropagation)))
      {{- if not .pod }} &&
      object.spec.replicas <= 1 && object.spec.strategy.type == "Recreate"
      {{- end }}))
  message: Only a workload's own disk, at /data, with one copy, and only if allowances gives its service one.
{{- end -}}

{{/*
Who may ask for a disk: only the platform's own Application for that service, which service.disks in fleet/service makes.
Kubernetes later writes on the request too, and leaves the mark in place.
*/}}
{{- define "fleet.diskRequests" }}
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata:
  name: {{ printf "persistentvolumeclaims.%s.platform.thecloudgeek.io" .domain }}
  annotations:
    argocd.argoproj.io/sync-wave: "-4"
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      - apiGroups: [""]
        apiVersions: ["v1"]
        operations: ["CREATE", "UPDATE"]
        resources: ["persistentvolumeclaims"]
  validations:
    - expression: >-
        object.metadata.name.split("--")[0] in {{ .services | toJson }} &&
        has(object.metadata.annotations) &&
        "argocd.argoproj.io/tracking-id" in object.metadata.annotations &&
        object.metadata.annotations["argocd.argoproj.io/tracking-id"].startsWith(
          "pf-disks-{{ .domain }}-" + object.metadata.name.split("--")[0] + ":")
      message: Only the platform may ask for a disk, and only for a service that allowances gives one.
{{- end -}}

{{/*
For a domain where "services" may have a secret. "name" is the expression that gives the workload's name.
The secret is optional, so the platform can allow it before the service uses it.
*/}}
{{- define "fleet.ownSecret" -}}
- expression: >-
    has(variables.pod.automountServiceAccountToken) && !variables.pod.automountServiceAccountToken &&
    (!has(variables.pod.imagePullSecrets) || variables.pod.imagePullSecrets.size() == 0) &&
    (!has(variables.pod.initContainers) || variables.pod.initContainers.size() == 0) &&
    (!has(variables.pod.ephemeralContainers) || variables.pod.ephemeralContainers.size() == 0) &&
    variables.pod.containers.all(c,
      (!has(c.envFrom) || c.envFrom.size() == 0) &&
      (!has(c.env) || c.env.all(e, !has(e.valueFrom))) &&
      (!has(c.volumeDevices) || c.volumeDevices.size() == 0))
  message: A secret is a file, never an environment variable, and a pod gets no token.
- expression: >-
    ((!has(variables.pod.volumes) || variables.pod.volumes.size() == 0) &&
      variables.pod.containers.all(c, !has(c.volumeMounts) || c.volumeMounts.size() == 0)) ||
    ({{ .name }}.split("--")[0] in {{ .services | toJson }} &&
      has(variables.pod.volumes) && variables.pod.volumes.size() == 1 &&
      variables.pod.volumes.all(v, v.name == {{ .name }} + "-app" &&
        has(v.secret) && v.secret.secretName == {{ .name }} + "-app" &&
        (!has(v.secret.optional) || !v.secret.optional) && !has(v.secret.items) &&
        has(v.secret.defaultMode) && v.secret.defaultMode == 292) &&
      variables.pod.containers.all(c, has(c.volumeMounts) && c.volumeMounts.size() == 1 &&
        c.volumeMounts.all(m, m.name == {{ .name }} + "-app" && m.mountPath == "/var/run/pf-app" &&
          has(m.readOnly) && m.readOnly && !has(m.subPath) && !has(m.subPathExpr) && !has(m.mountPropagation))))
  message: Only a workload's own secret, read-only, at /var/run/pf-app, and only if the platform allows its service one.
{{- end -}}

{{/*
Who may bring a locked secret: only the workload's own Application, for a service that the platform allows one.
The controller copies the template onto the Secret that it makes. A Secret of another type, or with
notes, can make Kubernetes write a token for an account into it, so both are refused.
*/}}
{{- define "fleet.sealedSecrets" }}
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata:
  name: {{ printf "sealedsecrets.%s.platform.thecloudgeek.io" .domain }}
  annotations:
    argocd.argoproj.io/sync-wave: "-4"
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      - apiGroups: ["bitnami.com"]
        apiVersions: ["v1alpha1"]
        operations: ["CREATE", "UPDATE"]
        resources: ["sealedsecrets"]
  validations:
    - expression: >-
        has(object.metadata.annotations) &&
        "argocd.argoproj.io/tracking-id" in object.metadata.annotations &&
        "{{ .domain }}-" + object.metadata.name ==
          object.metadata.annotations["argocd.argoproj.io/tracking-id"].split(":")[0] + "-app" &&
        object.metadata.name.endsWith("-app") &&
        {{ .services | toJson }}.exists(s, object.metadata.name == s + "-app" || object.metadata.name.startsWith(s + "--"))
      message: Only a workload's own secret, named like the workload with -app, and only if the platform allows its service one.
    - expression: >-
        !object.metadata.annotations.exists(a, a.startsWith("sealedsecrets.bitnami.com/"))
      message: Lock the secret with strict scope, which ties it to its name and namespace.
    - expression: >-
        !has(object.spec.template) ||
        ((!has(object.spec.template.type) || object.spec.template.type in ["", "Opaque"]) &&
         (!has(object.spec.template.metadata) ||
          ((!has(object.spec.template.metadata.annotations) || object.spec.template.metadata.annotations.size() == 0) &&
           (!has(object.spec.template.metadata.labels) || object.spec.template.metadata.labels.size() == 0))))
      message: Only a plain secret, of type Opaque, without labels or annotations.
{{- end -}}

{{/* The rule for pods, in a domain with secrets or disks. Other kinds could make a pod that no other rule reads. */}}
{{- define "fleet.podCredentials" }}
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata:
  name: {{ printf "pods.%s.platform.thecloudgeek.io" .domain }}
  annotations:
    argocd.argoproj.io/sync-wave: "-4"
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      - apiGroups: [""]
        apiVersions: ["v1"]
        operations: ["CREATE", "UPDATE"]
        resources: ["pods", "pods/ephemeralcontainers"]
  variables:
    - name: pod
      expression: object.spec
    - name: registry
      expression: {{ .registry | toJson | quote }}
  validations:
    - expression: >-
        object.metadata.labels["app.kubernetes.io/name"] == variables.pod.serviceAccountName &&
        variables.pod.containers.size() == 1 &&
        (({{ include "fleet.taggedImage" "variables.pod.serviceAccountName" | nindent 10 }}) ||
         ({{ include "fleet.pinnedImage" "variables.pod.serviceAccountName" | nindent 10 }})) &&
        request.userInfo.username in ["system:kube-controller-manager",
          "system:serviceaccount:kube-system:replicaset-controller",
          "system:serviceaccount:kube-system:job-controller"] &&
        object.metadata.ownerReferences.exists(r, r.controller == true &&
          ((r.apiVersion == "apps/v1" && r.kind == "ReplicaSet") ||
           (r.apiVersion == "batch/v1" && r.kind == "Job")))
      message: Only the registered workload controller may create this Pod.
    {{- if .disks }}
    {{- include "fleet.ownDisk" (dict "services" .disks "name" "variables.pod.serviceAccountName" "pod" true) | nindent 4 }}
    {{- else if .own }}
    {{- include "fleet.ownSecret" (dict "services" .own "name" "variables.pod.serviceAccountName") | nindent 4 }}
    {{- else }}
    {{- include "fleet.credentials" .secrets | nindent 4 }}
    {{- end }}
{{- end -}}

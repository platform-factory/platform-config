{{- define "fleet.batch" -}}
{{- range $kind := list "jobs" "cronjobs" }}
{{- $cron := eq $kind "cronjobs" }}
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata:
  name: {{ printf "%s.%s.platform.thecloudgeek.io" $kind $.domain }}
  annotations:
    argocd.argoproj.io/sync-wave: "-4"
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
      - apiGroups: ["batch"]
        apiVersions: ["v1"]
        operations: ["CREATE", "UPDATE"]
        resources: [{{ $kind }}]
  variables:
    - name: job
      expression: {{ ternary "object.spec.jobTemplate.spec" "object.spec" $cron }}
    - name: pod
      expression: variables.job.template.spec
    - name: workload
      expression: variables.pod.serviceAccountName
    - name: registry
      expression: {{ $.registry | toJson | quote }}
  validations:
    - expression: >-
        {{- if $cron }}
        object.spec.concurrencyPolicy == "Forbid" &&
        object.metadata.name == variables.workload &&
        {{- include "fleet.ownApplication" $.domain | nindent 8 }}
        {{- else }}
        (object.metadata.name == variables.workload &&
        {{- include "fleet.ownApplication" $.domain | nindent 10 }}) ||
        (request.userInfo.username in ["system:kube-controller-manager", "system:serviceaccount:kube-system:cronjob-controller",
            {{- /* It releases each Job when its CronJob is deleted. Without it that deletion never ends. */}}
            "system:serviceaccount:kube-system:generic-garbage-collector"] &&
          object.metadata.name.startsWith(variables.workload + "-") &&
          has(object.metadata.ownerReferences) &&
          object.metadata.ownerReferences.exists(r, r.controller == true &&
            r.apiVersion == "batch/v1" && r.kind == "CronJob" && r.name == variables.workload))
        {{- end }}
      message: Only registered batch workloads and their controller-created Jobs are allowed.
    - expression: >-
        variables.job.template.metadata.labels["app.kubernetes.io/name"] == variables.workload &&
        variables.pod.containers.size() == 1 &&
        {{- include "fleet.pinnedImage" "variables.workload" | nindent 8 }} &&
        variables.pod.restartPolicy == "Never" &&
        (!has(variables.job.parallelism) || variables.job.parallelism == 1) &&
        (!has(variables.job.completions) || variables.job.completions == 1) &&
        variables.job.backoffLimit <= 3 &&
        has(variables.job.activeDeadlineSeconds) && variables.job.activeDeadlineSeconds <= 3600
      message: Use a digest of the service's own image, one completion, at most three retries and a one-hour deadline.
    {{- if $.own }}
    {{- include "fleet.ownSecret" (dict "services" $.own "name" "variables.workload") | nindent 4 }}
    {{- else }}
    {{- include "fleet.credentials" $.secrets | nindent 4 }}
    {{- end }}
{{- end }}
{{- end -}}

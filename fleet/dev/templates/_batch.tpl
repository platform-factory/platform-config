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
  {{- if and $cron (empty $.schedules) }}
  validations:
    - expression: "false"
      message: This domain has no approved CronJob.
  {{- else }}
  variables:
    - name: job
      expression: {{ ternary "object.spec.jobTemplate.spec" "object.spec" $cron }}
    - name: pod
      expression: variables.job.template.spec
    - name: workload
      expression: variables.pod.serviceAccountName
    - name: images
      expression: {{ merge (dict) $.jobs $.schedules | toJson | quote }}
  validations:
    - expression: >-
        {{- if $cron }}
        object.spec.concurrencyPolicy == "Forbid" &&
        object.metadata.name == variables.workload &&
        variables.workload in {{ keys $.schedules | sortAlpha | toJson }}
        {{- else }}
        (object.metadata.name == variables.workload &&
          variables.workload in {{ keys $.jobs | sortAlpha | toJson }})
        {{- if $.schedules }}
        || (variables.workload in {{ keys $.schedules | sortAlpha | toJson }} &&
          request.userInfo.username in ["system:kube-controller-manager", "system:serviceaccount:kube-system:cronjob-controller"] &&
          object.metadata.name.startsWith(variables.workload + "-") &&
          has(object.metadata.ownerReferences) &&
          object.metadata.ownerReferences.exists(r, r.controller == true &&
            r.apiVersion == "batch/v1" && r.kind == "CronJob" && r.name == variables.workload))
        {{- end }}
        {{- end }}
      message: Only registered batch workloads and their controller-created Jobs are allowed.
    - expression: >-
        variables.job.template.metadata.labels["app.kubernetes.io/name"] == variables.workload &&
        variables.pod.containers.size() == 1 &&
        variables.pod.containers[0].image == variables.images[variables.workload] &&
        variables.pod.restartPolicy == "Never" &&
        (!has(variables.job.parallelism) || variables.job.parallelism == 1) &&
        (!has(variables.job.completions) || variables.job.completions == 1) &&
        variables.job.backoffLimit <= 3 &&
        has(variables.job.activeDeadlineSeconds) && variables.job.activeDeadlineSeconds <= 3600
      message: Use the approved image, one completion, at most three retries and a one-hour deadline.
    {{- include "fleet.credentials" $.secrets | nindent 4 }}
  {{- end }}
{{- end }}
{{- end -}}

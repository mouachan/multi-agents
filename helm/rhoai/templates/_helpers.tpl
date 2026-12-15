{{/* Apps domain, required */}}
{{- define "rhoai.domain" -}}
{{- if hasPrefix "REPLACE" .Values.cluster.domain }}{{ fail "cluster.domain is a placeholder: set the apps domain of the cluster" }}{{ end -}}
{{- .Values.cluster.domain -}}
{{- end -}}

{{/* Annotations of the operator CRs: CRDs installed by the operator (another app), objects
     the operator also writes (server-side apply keeps its fields) */}}
{{- define "rhoai.crAnnotations" -}}
argocd.argoproj.io/sync-options: SkipDryRunOnMissingResource=true,ServerSideApply=true
{{- end -}}

{{/* Apps domain, required */}}
{{- define "cluster-config.domain" -}}
{{- if hasPrefix "REPLACE" .Values.cluster.domain }}{{ fail "cluster.domain is a placeholder: set the apps domain of the cluster" }}{{ end -}}
{{- .Values.cluster.domain -}}
{{- end -}}

{{/* Sync options of operator CRs: their CRDs come with operators installed by another app */}}
{{- define "cluster-config.crAnnotations" -}}
argocd.argoproj.io/sync-options: SkipDryRunOnMissingResource=true
{{- end -}}

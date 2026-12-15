{{/*
Common labels
*/}}
{{- define "identity.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{/* Name of the Keycloak sync resources */}}
{{- define "identity.syncName" -}}
{{ .Release.Name }}-keycloak-sync
{{- end -}}

{{/* "true" when a value is empty or still a REPLACE_* placeholder */}}
{{- define "identity.isPlaceholder" -}}
{{- $v := toString (. | default "") -}}
{{- if or (not $v) (hasPrefix "REPLACE" $v) -}}true{{- end -}}
{{- end -}}

{{/* users.txt of the sync job: username|group,group|firstName|lastName */}}
{{- define "identity.usersFile" -}}
{{- range .Values.users }}
{{- if or (contains "|" .username) (contains "," .username) }}{{ fail (printf "invalid username %q" .username) }}{{ end }}
{{ .username }}|{{ join "," (.groups | default list) }}|{{ .firstName | default "" }}|{{ .lastName | default "" }}
{{- end }}
{{- end -}}

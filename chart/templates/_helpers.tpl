{{- define "job-scheduler-mcp.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "job-scheduler-mcp.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{ .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else if .Release.Name -}}
{{ .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else -}}
{{ .Chart.Name }}
{{- end }}
{{- end -}}

{{- define "job-scheduler-mcp.labels" -}}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
app.kubernetes.io/name: {{ include "job-scheduler-mcp.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.Version }}
app.kubernetes.io/component: server
{{- end -}}

{{- define "job-scheduler-mcp.selectorLabels" -}}
app.kubernetes.io/name: {{ include "job-scheduler-mcp.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "job-scheduler-mcp.imageRef" -}}
{{- .Values.image.repository }}:{{ .Values.image.tag | default "latest" }}
{{- end -}}

{{- define "job-scheduler-mcp.runnerImageRef" -}}
{{- .Values.runnerImage.repository }}:{{ .Values.runnerImage.tag | default .Values.image.tag | default "latest" }}
{{- end -}}

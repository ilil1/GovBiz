{{- define "govbiz.workload" -}}
Service:
  {{ .Values.profile }}:
    spec:
      clusterIP: None
      selector:
        app.kubernetes.io/name: {{ .Values.profile }}
      ports:
      - name: amqp
        port: 5672
        targetPort: amqp
      - name: management
        port: 15672
        targetPort: management
StatefulSet:
  {{ .Values.profile }}:
    spec:
      serviceName: {{ .Values.profile }}
      replicas: 1
      persistentVolumeClaimRetentionPolicy:
        whenDeleted: Retain
        whenScaled: Retain
      selector:
        matchLabels:
          app.kubernetes.io/name: {{ .Values.profile }}
      template:
        metadata:
          labels:
            app.kubernetes.io/name: {{ .Values.profile }}
        spec:
          automountServiceAccountToken: false
          terminationGracePeriodSeconds: 60
          securityContext:
            runAsNonRoot: true
            runAsUser: 999
            runAsGroup: 999
            fsGroup: 999
            seccompProfile:
              type: RuntimeDefault
          {{- with .Values.nodeSelector }}
          nodeSelector: {{- toYaml . | nindent 12 }}
          {{- end }}
          containers:
          - name: {{ .Values.profile }}
            image: {{ .Values.image | quote }}
            {{- toYaml .Values.container | nindent 12 }}
            ports:
            - name: amqp
              containerPort: 5672
            - name: management
              containerPort: 15672
            securityContext:
              allowPrivilegeEscalation: false
              capabilities:
                drop:
                - ALL
            startupProbe:
              tcpSocket:
                port: amqp
              periodSeconds: 10
              timeoutSeconds: 5
              failureThreshold: 30
            readinessProbe:
              tcpSocket:
                port: amqp
              periodSeconds: 15
              timeoutSeconds: 5
              failureThreshold: 3
            volumeMounts:
            - name: data
              mountPath: /var/lib/{{ .Values.profile }}
          volumes:
          - name: data
            persistentVolumeClaim:
              claimName: {{ get .Values.existingClaims .Values.profile | quote }}
{{- end -}}

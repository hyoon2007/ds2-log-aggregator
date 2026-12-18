{{- define "aggregator.firewallGate" -}}
- name: wait-for-worker-firewall
  image: python:3.12-alpine
  command: [python, -c]
  args:
    - |
      import json, os, time
      from pathlib import Path
      snapshot = Path("/etc/ds2-firewall/status.json")
      firewall = int(os.environ["FIREWALL_ID"])
      pool = int(os.environ["LKE_POOL_ID"])
      node = os.environ["NODE_NAME"]
      ip = os.environ["HOST_IP"]
      while True:
          try:
              status = json.loads(snapshot.read_text())
              if (status.get("id") == firewall and status.get("pool") == pool
                      and status.get("expires", 0) > time.time() and ip in status.get("nodes", {}).get(node, [])):
                  break
          except (OSError, ValueError):
              pass
          print("Waiting for the worker's Cloud Firewall to be verified", flush=True)
          time.sleep(5)
  env:
    - {name: FIREWALL_ID, value: {{ .Values.firewallSync.id | toString | quote }}}
    - {name: LKE_POOL_ID, value: {{ .Values.firewallSync.poolId | toString | quote }}}
    - name: NODE_NAME
      valueFrom: {fieldRef: {fieldPath: spec.nodeName}}
    - name: HOST_IP
      valueFrom: {fieldRef: {fieldPath: status.hostIP}}
  securityContext:
    allowPrivilegeEscalation: false
    readOnlyRootFilesystem: true
    capabilities: {drop: [ALL]}
  resources:
    requests: {cpu: 10m, memory: 24Mi}
    limits: {cpu: 100m, memory: 64Mi}
  volumeMounts:
    - {name: firewall-status, mountPath: /etc/ds2-firewall, readOnly: true}
{{- end }}

apiVersion: v1
kind: Service
metadata:
  name: ${project_name}
  labels:
    app: ${project_name}
spec:
  type: ${service_type}
  selector:
    app: ${project_name}
  ports:
    - protocol: TCP
      port: ${container_port}
      targetPort: ${container_port}

pipeline {
    agent any

    tools {
        maven '${maven_tool_name}'
        jdk '${jdk_tool_name}'
    }

    parameters {
        string(name: 'GIT_URL', defaultValue: '${git_url}', description: 'GitLab repository URL')
        string(name: 'GIT_BRANCH', defaultValue: '${branch}', description: 'Git branch to build')
        string(name: 'HARBOR_REGISTRY', defaultValue: '${harbor_registry}', description: 'Harbor Docker registry host without http:// or https://')
        string(name: 'HARBOR_PROJECT', defaultValue: '${harbor_project}', description: 'Harbor project name')
        string(name: 'IMAGE_NAME', defaultValue: '${image_name}', description: 'Docker image name')
        string(name: 'NAMESPACE', defaultValue: '${namespace}', description: 'Kubernetes namespace for deployment')
        booleanParam(name: 'APPLY_CHANGES', defaultValue: false, description: 'false runs dry-run only; true enables manual approval and real apply')
        string(name: 'GITLAB_CREDENTIALS_ID', defaultValue: '${gitlab_credentials_id}', description: 'Jenkins credentials ID for GitLab')
        string(name: 'HARBOR_CREDENTIALS_ID', defaultValue: '${harbor_credentials_id}', description: 'Jenkins credentials ID for Harbor')
        string(name: 'KUBECONFIG_PATH', defaultValue: '${kubeconfig_path}', description: 'Optional kubeconfig path; leave empty to use the agent default')
    }

    environment {
        IMAGE_REGISTRY = "${params.HARBOR_REGISTRY}/${params.HARBOR_PROJECT}"
        IMAGE_NAME = "${params.IMAGE_NAME}"
        ARTIFACT_DIR = '${artifact_subdir}'
    }

    stages {
        stage('Preflight Parameters') {
            steps {
                script {
                    def requiredParams = [
                        'GIT_URL',
                        'GIT_BRANCH',
                        'HARBOR_REGISTRY',
                        'HARBOR_PROJECT',
                        'IMAGE_NAME',
                        'NAMESPACE',
                        'GITLAB_CREDENTIALS_ID',
                        'HARBOR_CREDENTIALS_ID'
                    ]
                    requiredParams.each { p ->
                        if (!params[p]?.trim()) {
                            error "Missing required Jenkins parameter: ${p}"
                        }
                    }
                    if (params.HARBOR_REGISTRY.startsWith('http://') || params.HARBOR_REGISTRY.startsWith('https://')) {
                        error 'HARBOR_REGISTRY must not include http:// or https://'
                    }
                }
            }
        }

        stage('Checkout') {
            steps {
                checkout([
                    $class: 'GitSCM',
                    branches: [[name: "*/${params.GIT_BRANCH}"]],
                    userRemoteConfigs: [[url: params.GIT_URL, credentialsId: params.GITLAB_CREDENTIALS_ID]]
                ])
                script {
                    env.GIT_COMMIT_SHORT = sh(script: 'git rev-parse --short=7 HEAD', returnStdout: true).trim()
                    env.IMAGE_TAG = "git-${env.GIT_COMMIT_SHORT}"
                    sh 'chmod +x ${artifact_subdir}/*.sh'
                }
            }
        }

        stage('Unit Test and Maven Package') {
            steps {
                sh 'mvn -B -f ${pom_path} clean test package'
            }
        }

        stage('Validate Image Tag') {
            steps {
                sh '${artifact_subdir}/validate_image_tag.sh "${IMAGE_TAG}"'
            }
        }

        stage('Docker Build') {
            steps {
                sh """
                    docker build \
                        -t ${IMAGE_REGISTRY}/${params.IMAGE_NAME}:${IMAGE_TAG} \
                        -f ${artifact_subdir}/Dockerfile .
                """
            }
        }

        stage('Docker Push to Harbor') {
            steps {
                withCredentials([usernamePassword(
                    credentialsId: params.HARBOR_CREDENTIALS_ID,
                    usernameVariable: 'HARBOR_USER',
                    passwordVariable: 'HARBOR_PASS'
                )]) {
                    sh 'echo "${HARBOR_PASS}" | docker login "${params.HARBOR_REGISTRY}" -u "${HARBOR_USER}" --password-stdin'
                    sh 'docker push "${IMAGE_REGISTRY}/${IMAGE_NAME}:${IMAGE_TAG}"'
                }
            }
        }

        stage('Deploy Dry-run and Diff') {
            steps {
                withEnv([
                    'APPLY_CHANGES=false',
                    "IMAGE_REGISTRY=${IMAGE_REGISTRY}",
                    "IMAGE_NAME=${params.IMAGE_NAME}",
                    "IMAGE_TAG=${IMAGE_TAG}",
                    "NAMESPACE=${params.NAMESPACE}",
                    "KUBECONFIG=${params.KUBECONFIG_PATH}"
                ]) {
                    sh '${artifact_subdir}/deploy.sh'
                }
            }
        }

        stage('Manual Approval') {
            when {
                expression { return params.APPLY_CHANGES }
            }
            steps {
                input message: 'Confirm real Kubernetes deployment?', ok: 'Apply'
            }
        }

        stage('Deploy Apply') {
            when {
                expression { return params.APPLY_CHANGES }
            }
            steps {
                withEnv([
                    'APPLY_CHANGES=true',
                    "IMAGE_REGISTRY=${IMAGE_REGISTRY}",
                    "IMAGE_NAME=${params.IMAGE_NAME}",
                    "IMAGE_TAG=${IMAGE_TAG}",
                    "NAMESPACE=${params.NAMESPACE}",
                    "KUBECONFIG=${params.KUBECONFIG_PATH}"
                ]) {
                    sh '${artifact_subdir}/deploy.sh'
                }
            }
        }

        stage('Rollout Verification') {
            when {
                expression { return params.APPLY_CHANGES }
            }
            steps {
                withEnv([
                    "DEPLOYMENT=${params.IMAGE_NAME}",
                    "SERVICE=${params.IMAGE_NAME}",
                    "NAMESPACE=${params.NAMESPACE}",
                    "KUBECONFIG=${params.KUBECONFIG_PATH}",
                    "HEALTH_PATH=${health_check_path}",
                    "METRICS_PATH=${metrics_path}"
                ]) {
                    sh '${artifact_subdir}/smoke_test_and_rollout_status.sh'
                }
            }
            post {
                failure {
                    withEnv([
                        "DEPLOYMENT=${params.IMAGE_NAME}",
                        "NAMESPACE=${params.NAMESPACE}",
                        "KUBECONFIG=${params.KUBECONFIG_PATH}"
                    ]) {
                        sh '${artifact_subdir}/rollback.sh'
                    }
                }
            }
        }
    }

    post {
        always {
            echo "Pipeline finished. IMAGE_TAG=${env.IMAGE_TAG}"
        }
    }
}

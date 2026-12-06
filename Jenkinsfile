    pipeline {
    agent any

    options {
        disableConcurrentBuilds()
        timestamps()
    }

    environment {
        DOCKERHUB_USER    = 'tingdulal'
        API_IMAGE         = "${DOCKERHUB_USER}/sellorita-api"
        WORKER_IMAGE      = "${DOCKERHUB_USER}/sellorita-worker"
        WORKER_BASE_IMAGE = "${DOCKERHUB_USER}/sellorita-worker-base:latest"
        FRONTEND_IMAGE    = "${DOCKERHUB_USER}/sellorita-frontend"
        TEST_IMAGE     = "sellorita-test:ci"
        CI_PROJECT     = "sellorita-ci-${BUILD_NUMBER}"
        KUBECONFIG     = '/etc/rancher/k3s/k3s.yaml'
        K8S_NS         = 'sellorita'
    }

    stages {
        stage('1. Checkout') {
            steps {
                checkout scm
            }
        }

        stage('2. Lint & Automated Tests') {
            steps {
                sh '''
                    set -eu
                    cp .env.example .env
                    docker build -f docker/Dockerfile.test -t "${TEST_IMAGE}" .
                    docker compose -p "${CI_PROJECT}" -f docker/docker-compose.dev.yml up -d --wait postgres redis minio
                    docker compose -p "${CI_PROJECT}" -f docker/docker-compose.dev.yml up minio-init --exit-code-from minio-init

                    docker run --rm \
                      -u "$(id -u):$(id -g)" \
                      --network host \
                      -v "${WORKSPACE}:/workspace" \
                      -w /workspace \
                      -e HOME=/tmp \
                      "${TEST_IMAGE}" \
                      sh -c 'ruff check . && pytest tests/ --junitxml=results.xml'
                '''
            }
            post {
                always {
                    junit allowEmptyResults: false, testResults: 'results.xml'
                }
            }
        }

        stage('3. LLM Eval Gate') {
            steps {
                sh '''
                    set -eu
                    docker run --rm \
                      -u "$(id -u):$(id -g)" \
                      --network host \
                      -v "${WORKSPACE}:/workspace" \
                      -w /workspace \
                      -e HOME=/tmp \
                      -e PYTHONPATH=/workspace/services/api_gateway:/workspace/services/agent_worker \
                      "${TEST_IMAGE}" \
                      sh -c 'sellorita-migrate && python evals/run_evals.py --threshold 0.8'
                '''
            }
            post {
                always {
                    archiveArtifacts artifacts: 'evals/reports/*.json', allowEmptyArchive: true
                }
            }
        }

        stage('4. Build & Push Images') {
            steps {
                withCredentials([usernamePassword(
                    credentialsId: 'dockerhub-creds',
                    usernameVariable: 'DH_USER',
                    passwordVariable: 'DH_PASS'
                )]) {
                    sh '''
                        set -eu
                        echo "$DH_PASS" | docker login -u "$DH_USER" --password-stdin

                        docker build -f docker/Dockerfile.api \
                          -t "${API_IMAGE}:${BUILD_NUMBER}" \
                          -t "${API_IMAGE}:latest" .

                        # Reuse pre-built static runtime image; bootstrap once on Docker Hub if absent
                        if ! docker pull "${WORKER_BASE_IMAGE}"; then
                            docker build -f docker/Dockerfile.worker-base -t "${WORKER_BASE_IMAGE}" .
                            docker push "${WORKER_BASE_IMAGE}"
                        fi

                        docker build -f docker/Dockerfile.worker \
                          --build-arg "WORKER_BASE_IMAGE=${WORKER_BASE_IMAGE}" \
                          -t "${WORKER_IMAGE}:${BUILD_NUMBER}" \
                          -t "${WORKER_IMAGE}:latest" .

                        docker build -f docker/Dockerfile.frontend \
                          -t "${FRONTEND_IMAGE}:${BUILD_NUMBER}" \
                          -t "${FRONTEND_IMAGE}:latest" .

                        docker push "${API_IMAGE}:${BUILD_NUMBER}"
                        docker push "${API_IMAGE}:latest"
                        docker push "${WORKER_IMAGE}:${BUILD_NUMBER}"
                        docker push "${WORKER_IMAGE}:latest"
                        docker push "${FRONTEND_IMAGE}:${BUILD_NUMBER}"
                        docker push "${FRONTEND_IMAGE}:latest"

                        docker logout
                        # Prune older numeric build tags locally before K3s pulls new images
                        for repo in "${API_IMAGE}" "${WORKER_IMAGE}" "${FRONTEND_IMAGE}"; do
                            docker images "${repo}" --format '{{.Tag}}' | grep -Ev "^(latest|${BUILD_NUMBER}|<none>)$" | xargs -r -I{} docker rmi "${repo}:{}" || true
                        done
                        docker image prune -f || true
                    '''
                }
            }
        }

        stage('5. Migrate & Live Patch K8s') {
            steps {
                sh '''
                    set -eu
                    # Ensure base cluster manifests are synced and Vault injector is ready
                    kubectl apply -f k8s/namespace.yaml -f k8s/configmap.yaml -f k8s/ingress.yaml
                    kubectl rollout status deployment/vault-agent-injector -n vault --timeout=90s

                    # Run DB migration Job using the new build tag before rolling out pods
                    kubectl delete job db-migrate -n "${K8S_NS}" --ignore-not-found
                    sed "s|${API_IMAGE}:latest|${API_IMAGE}:${BUILD_NUMBER}|g" k8s/jobs/db-migrate.yaml \
                      | kubectl apply -f -
                    kubectl wait --for=condition=complete job/db-migrate -n "${K8S_NS}" --timeout=600s

                    # Zero-downtime RollingUpdate live patch on K3s Deployments
                    kubectl set image deployment/api-gateway api-gateway="${API_IMAGE}:${BUILD_NUMBER}" -n "${K8S_NS}"
                    kubectl set image deployment/agent-worker agent-worker="${WORKER_IMAGE}:${BUILD_NUMBER}" -n "${K8S_NS}"
                    kubectl set image deployment/celery-beat celery-beat="${WORKER_IMAGE}:${BUILD_NUMBER}" -n "${K8S_NS}"
                    kubectl set image deployment/frontend frontend="${FRONTEND_IMAGE}:${BUILD_NUMBER}" -n "${K8S_NS}"

                    kubectl rollout status deployment/api-gateway -n "${K8S_NS}" --timeout=600s
                    kubectl rollout status deployment/agent-worker -n "${K8S_NS}" --timeout=600s
                    kubectl rollout status deployment/celery-beat -n "${K8S_NS}" --timeout=600s
                    kubectl rollout status deployment/frontend -n "${K8S_NS}" --timeout=600s
                '''
            }
        }
    }

    post {
        always {
            sh '''
                rm -f .env
                docker compose -p "${CI_PROJECT}" -f docker/docker-compose.dev.yml down -v --remove-orphans || true
                for repo in "${API_IMAGE}" "${WORKER_IMAGE}" "${FRONTEND_IMAGE}"; do
                    docker images "${repo}" --format '{{.Tag}}' | grep -Ev "^(latest|${BUILD_NUMBER}|<none>)$" | xargs -r -I{} docker rmi "${repo}:{}" || true
                done
                docker image prune -f || true
                docker builder prune -f --reserved-space=4GB || true
            '''
        }
    }
}

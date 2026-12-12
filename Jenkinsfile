// Deploys only from main: works for a Multibranch job (BRANCH_NAME=main) and for a plain
// Pipeline-from-SCM job (GIT_BRANCH=origin/main). Other branches still lint, test and eval.
def isMainBranch() {
    def b = env.BRANCH_NAME ?: env.GIT_BRANCH ?: ''
    return b == 'main' || b == 'origin/main'
}

pipeline {
    agent any

    options {
        disableConcurrentBuilds()
        timestamps()
    }

    parameters {
        booleanParam(name: 'REAL_EVALS', defaultValue: false,
            description: 'Also run the TWEET golden set against the real LLM (needs the openrouter-api-key credential)')
    }

    environment {
        DOCKERHUB_USER   = 'tingdulal'
        API_IMAGE        = "${DOCKERHUB_USER}/sellorita-api"
        WORKER_IMAGE     = "${DOCKERHUB_USER}/sellorita-worker"
        WORKER_BASE_REPO = "${DOCKERHUB_USER}/sellorita-worker-base"
        FRONTEND_IMAGE   = "${DOCKERHUB_USER}/sellorita-frontend"
        TEST_IMAGE       = "sellorita-test:ci"
        CI_PROJECT       = "sellorita-ci-${BUILD_NUMBER}"
        KUBECONFIG       = '/etc/rancher/k3s/k3s.yaml'
        K8S_NS           = 'sellorita'
        VAULT_ADDR       = 'http://127.0.0.1:8200'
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
                    junit allowEmptyResults: true, testResults: 'results.xml'
                }
            }
        }

        // Every build: the golden set through the pipeline in MOCK_MODE (seconds, free).
        // Catches broken plumbing, not prompt quality; that is Stage 3b.
        stage('3a. LLM Eval Gate (mock smoke)') {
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
                      sh -c 'sellorita-migrate && python evals/run_evals.py --threshold 0.8 --report evals/reports/mock.json'
                '''
            }
        }

        // The real LLMOps gate: when a prompt, an agent or the LLM client changed (or on
        // demand), the TWEET cases run against the real model and must pass QA. TWEET is
        // text-only, so it runs in the test image (no Chrome/HyperFrames needed) and costs
        // a few cents. Needs a Jenkins "Secret text" credential with id openrouter-api-key.
        stage('3b. LLM Eval Gate (real LLM, TWEET)') {
            when {
                anyOf {
                    expression { params.REAL_EVALS }
                    changeset 'services/agent_worker/worker/prompts/**'
                    changeset 'services/agent_worker/worker/agents/**'
                    changeset 'services/agent_worker/worker/llm/**'
                    changeset 'evals/**'
                }
            }
            steps {
                withCredentials([string(credentialsId: 'openrouter-api-key', variable: 'LLM_API_KEY')]) {
                    sh '''
                        set -eu
                        docker run --rm \
                          -u "$(id -u):$(id -g)" \
                          --network host \
                          -v "${WORKSPACE}:/workspace" \
                          -w /workspace \
                          -e HOME=/tmp \
                          -e PYTHONPATH=/workspace/services/api_gateway:/workspace/services/agent_worker \
                          -e MOCK_MODE=false \
                          -e LLM_API_KEY \
                          -e LLM_REASONING=low \
                          "${TEST_IMAGE}" \
                          python evals/run_evals.py --formats TWEET --threshold 0.8 --report evals/reports/real-tweet.json
                    '''
                }
            }
        }

        stage('4. Build & Push Images') {
            when { expression { isMainBranch() } }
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

                        # The ~1.7 GB runtime base is tagged with a hash of its Dockerfile: it is
                        # rebuilt exactly when that file changes and pulled from Docker Hub otherwise.
                        BASE_TAG="$(sha256sum docker/Dockerfile.worker-base | cut -c1-12)"
                        WORKER_BASE_IMAGE="${WORKER_BASE_REPO}:${BASE_TAG}"
                        if ! docker pull "${WORKER_BASE_IMAGE}"; then
                            docker build -f docker/Dockerfile.worker-base \
                              -t "${WORKER_BASE_IMAGE}" -t "${WORKER_BASE_REPO}:latest" .
                            docker push "${WORKER_BASE_IMAGE}"
                            docker push "${WORKER_BASE_REPO}:latest"  # used by local docker compose
                        fi

                        docker build -f docker/Dockerfile.worker \
                          --build-arg "WORKER_BASE_IMAGE=${WORKER_BASE_IMAGE}" \
                          -t "${WORKER_IMAGE}:${BUILD_NUMBER}" \
                          -t "${WORKER_IMAGE}:latest" .

                        docker build -f docker/Dockerfile.frontend \
                          -t "${FRONTEND_IMAGE}:${BUILD_NUMBER}" \
                          -t "${FRONTEND_IMAGE}:latest" .

                        for image in "${API_IMAGE}" "${WORKER_IMAGE}" "${FRONTEND_IMAGE}"; do
                            docker push "${image}:${BUILD_NUMBER}"
                            docker push "${image}:latest"
                        done

                        docker logout
                    '''
                }
            }
        }

        stage('5. Migrate & Live Patch K8s') {
            when { expression { isMainBranch() } }
            steps {
                sh '''
                    set -eu

                    # Vault starts sealed after a VM reboot; the vault-unseal systemd unit
                    # (Ansible roles/hashicorp) unseals it. Fail clearly instead of leaving
                    # every pod stuck in its vault-agent-init container.
                    if ! curl -fsS "${VAULT_ADDR}/v1/sys/seal-status" | grep -q '"sealed":false'; then
                        echo "Vault at ${VAULT_ADDR} is sealed or down: run 'sudo systemctl start vault-unseal' or re-run the Ansible hashicorp role." >&2
                        exit 1
                    fi
                    kubectl rollout status deployment/vault-agent-injector -n vault --timeout=300s

                    # 1. Data layer first (also creates everything on a fresh cluster).
                    kubectl apply -f k8s/namespace.yaml
                    kubectl apply -f k8s/vault/vault-rbac.yaml -f k8s/configmap.yaml \
                      -f k8s/services/ -f k8s/statefulsets/
                    for sts in postgres redis minio; do
                        kubectl rollout status "statefulset/${sts}" -n "${K8S_NS}" --timeout=300s
                    done

                    # 2. Migrate the schema with the new image before any new pod starts.
                    kubectl delete job db-migrate -n "${K8S_NS}" --ignore-not-found
                    sed "s|${API_IMAGE}:latest|${API_IMAGE}:${BUILD_NUMBER}|g" k8s/jobs/db-migrate.yaml \
                      | kubectl apply -f -
                    kubectl wait --for=condition=complete job/db-migrate -n "${K8S_NS}" --timeout=600s

                    # 3. Apply every manifest (k8s/kustomization.yaml) with the images pinned to
                    #    this build: changed probes, resources, HPA/KEDA etc. roll out too.
                    #    RollingUpdate (maxUnavailable: 0) + readiness probes = no downtime.
                    rm -rf .deploy && mkdir .deploy
                    cat > .deploy/kustomization.yaml <<EOF
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - ../k8s
images:
  - name: ${API_IMAGE}
    newTag: "${BUILD_NUMBER}"
  - name: ${WORKER_IMAGE}
    newTag: "${BUILD_NUMBER}"
  - name: ${FRONTEND_IMAGE}
    newTag: "${BUILD_NUMBER}"
EOF
                    kubectl apply -k .deploy

                    kubectl wait --for=condition=complete job/minio-init -n "${K8S_NS}" --timeout=300s
                    for deploy in api-gateway agent-worker celery-beat frontend; do
                        kubectl rollout status "deployment/${deploy}" -n "${K8S_NS}" --timeout=600s
                    done
                '''
            }
        }
    }

    post {
        always {
            archiveArtifacts artifacts: 'evals/reports/*.json', allowEmptyArchive: true
            sh '''
                rm -rf .env .deploy
                docker compose -p "${CI_PROJECT}" -f docker/docker-compose.dev.yml down -v --remove-orphans || true
                # Keep the 50 GB VM disk in check: drop all but this build's app image tags.
                for repo in "${API_IMAGE}" "${WORKER_IMAGE}" "${FRONTEND_IMAGE}"; do
                    docker images "${repo}" --format '{{.Tag}}' | grep -Ev "^(latest|${BUILD_NUMBER}|<none>)$" | xargs -r -I{} docker rmi "${repo}:{}" || true
                done
                docker image prune -f || true
                docker builder prune -f --reserved-space=4GB || true
            '''
        }
    }
}

pipeline {
    agent any
    environment {
        PATH = "/opt/academic-translate-tools/bin:/opt/nodejs/bin:${env.PATH}"
        UV_DEFAULT_INDEX = 'https://pypi.tuna.tsinghua.edu.cn/simple'
        UV_HTTP_TIMEOUT = '60'
    }
    options {
        disableConcurrentBuilds()
        skipDefaultCheckout(true)
        buildDiscarder(logRotator(numToKeepStr: '15', artifactNumToKeepStr: '5'))
        timeout(time: 60, unit: 'MINUTES')
    }
    parameters {
        booleanParam(name: 'DEPLOY', defaultValue: true, description: '构建后通过 SSH 部署到任务所属环境；关闭则仅构建测试')
        string(name: 'APP_PORT', defaultValue: '9011', description: '仅回环后端端口；HTTPS9010由Nginx提供')
        string(name: 'UAT_DEPLOY_HOST', defaultValue: '192.168.21.121', description: 'UAT 部署主机')
        string(name: 'UAT_DEPLOY_USER', defaultValue: 'wuzhiyuan', description: 'UAT 部署 SSH 用户')
        string(name: 'UAT_APP_ROOT', defaultValue: '/software_team/app', description: 'UAT 应用父目录，实际目录为其下 academic-translate')
        string(name: 'UAT_SSH_CREDENTIAL_ID', defaultValue: 'uat-121-wuzhiyuan', description: 'UAT SSH 用户名口令凭据')
        string(name: 'PRD_DEPLOY_HOST', defaultValue: '10.1.5.220', description: '生产部署主机')
        string(name: 'PRD_DEPLOY_USER', defaultValue: 'webmaster', description: '生产部署 SSH 用户')
        string(name: 'PRD_APP_ROOT', defaultValue: '/home/webmaster/app', description: '生产应用父目录，实际目录为其下 academic-translate')
        string(name: 'PRD_SSH_CREDENTIAL_ID', defaultValue: 'prd-220-webmaster', description: '生产 SSH 用户名口令凭据')
    }
    stages {
        stage('获取代码') { steps { checkout scm } }
        stage('环境检查') { steps { sh 'bash scripts/jenkins.sh check' } }
        stage('构建与测试') { steps { sh 'bash scripts/jenkins.sh build' } }
        stage('归档发布包') {
            steps { archiveArtifacts artifacts: 'ci-output/*.tar.gz,ci-output/*.sha256', fingerprint: true }
        }
        stage('部署与健康检查') {
            when { expression { params.DEPLOY } }
            steps {
                script {
                    def job = env.JOB_NAME ?: ''
                    def isPrd = job.startsWith('prd/')
                    def isUat = job.startsWith('uat/')
                    if (isPrd == isUat) {
                        error('任务必须位于 uat 或 prd 文件夹中，拒绝部署')
                    }
                    def host
                    def userName
                    def root
                    def cred
                    def envName
                    if (isPrd) {
                        host = '10.1.5.220'
                        userName = 'webmaster'
                        root = '/home/webmaster/app'
                        cred = 'prd-220-webmaster'
                        envName = 'prd'
                        if (params.PRD_DEPLOY_HOST != host || params.PRD_DEPLOY_USER != userName || params.PRD_APP_ROOT != root || params.PRD_SSH_CREDENTIAL_ID != cred) {
                            error('生产参数与 10.1.5.220 / webmaster / /home/webmaster/app 不一致')
                        }
                    } else {
                        host = '192.168.21.121'
                        userName = 'wuzhiyuan'
                        root = '/software_team/app'
                        cred = 'uat-121-wuzhiyuan'
                        envName = 'uat'
                        if (params.UAT_DEPLOY_HOST != host || params.UAT_DEPLOY_USER != userName || params.UAT_APP_ROOT != root || params.UAT_SSH_CREDENTIAL_ID != cred) {
                            error('UAT 参数与 192.168.21.121 / wuzhiyuan / /software_team/app 不一致')
                        }
                    }
                    withCredentials([usernamePassword(credentialsId: cred, usernameVariable: 'DEPLOY_SSH_USER', passwordVariable: 'DEPLOY_SSH_PASSWORD')]) {
                        if (env.DEPLOY_SSH_USER != userName) {
                            error("${envName} 凭据用户与部署用户 ${userName} 不一致")
                        }
                        sh """
                            export DEPLOY_SSH="\$DEPLOY_SSH_USER@${host}"
                            export APP_HOME='${root}/academic-translate'
                            export TARGET_HOST='${host}'
                            export DEPLOY_ENV='${envName}'
                            bash scripts/jenkins.sh deploy
                        """
                    }
                }
            }
        }
    }
    post {
        always { archiveArtifacts artifacts: 'ci-output/*.log', allowEmptyArchive: true }
        failure { echo '流水线失败，请检查阶段日志；若新版本启动检查失败，部署脚本会尝试恢复旧版本。' }
    }
}

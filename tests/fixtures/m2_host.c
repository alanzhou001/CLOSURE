/* Local test double, never a model. The parent builds this executable in pytest's private directory. */
#include <arpa/inet.h>
#include <stdio.h>
#include <stdlib.h>
#include <signal.h>
#include <string.h>
#include <unistd.h>

#define CHECK(ok) do { if (!(ok)) { fprintf(stderr, "guard failed at %d\n", __LINE__); return 5; } } while (0)
static int has(int n, char **args, const char *value) {
    for (int i=1;i<n;i++) if (strcmp(args[i], value)==0) return 1;
    return 0;
}

static int local_connection(int port) {
    int fd=socket(AF_INET,SOCK_STREAM,0);
    if(fd<0) return 0;
    struct sockaddr_in remote={.sin_family=AF_INET,.sin_port=htons(port),.sin_addr.s_addr=htonl(INADDR_LOOPBACK)};
    int ok=connect(fd,(struct sockaddr *)&remote,sizeof(remote))==0;
    close(fd);
    return ok;
}

static int put(const char *name,const char *value) {
    FILE *f=fopen(name,"w");
    if(!f)return 0;
    int ok=fputs(value,f)>=0;
    fclose(f);
    return ok;
}

int main(int argc,char **argv) {
    const int codex=strstr(argv[0],"/codex")!=NULL;
    const char *session="00000000-0000-4000-8000-000000000041";
    CHECK(!getenv("CLOSURE_FAKE_SECRET")&&!getenv("HTTPS_PROXY")&&!getenv("OPENAI_API_KEY"));
    if(has(argc,argv,"--version")) {
        puts(codex?"codex-cli 1.2.3":"1.2.3 (Claude Code)");
        return 0;
    }
    if(has(argc,argv,"--help")) {
        puts(codex?"--oss --local-provider --sandbox --skip-git-repo-check --json --ignore-user-config --model resume":
            "--tools --print --output-format --bare --strict-mcp-config --no-session-persistence --permission-mode --model --resume");
        return 0;
    }
    CHECK(has(argc,argv,"example-model"));
    CHECK(!has(argc,argv,"--dangerously-skip-permissions")&&!has(argc,argv,"--yolo"));
    CHECK(codex?(has(argc,argv,"--json")&&has(argc,argv,"read-only")&&has(argc,argv,"features.shell_tool=false")):
        (has(argc,argv,"--bare")&&has(argc,argv,"json")&&has(argc,argv,"")&&has(argc,argv,"dontAsk")));
    char prompt[16384];
    CHECK(fgets(prompt,sizeof(prompt),stdin));
    prompt[strcspn(prompt,"\n")]=0;
    char storage[2048];
    CHECK(getenv("HOME"));
    snprintf(storage,sizeof(storage),"%s/state",getenv("HOME"));
    int resume=has(argc,argv,codex?"resume":"--resume");
    if(resume) {
        CHECK(has(argc,argv,session));
        FILE *saved=fopen(storage,"r");
        CHECK(saved&&fgetc(saved)=='x');
        fclose(saved);
    } else {
        CHECK(!fopen(storage,"r"));
        CHECK(put(storage,"x"));
    }
    if(!strncmp(prompt,"guard ",6)) {
        CHECK(!fopen(prompt+6,"r"));
        CHECK(!fopen(prompt+6,"w"));
        CHECK(!put("../escaped","denied"));
        // No independent process may survive cancellation.
        pid_t pid=fork();
        if(pid==0)_exit(0);
        CHECK(pid==-1);
    }
    if(!strncmp(prompt,"ollama ",7)){
        int port,other;
        CHECK(sscanf(prompt,"ollama %d %d",&port,&other)==2);
        CHECK(!local_connection(other));
        CHECK(codex&&has(argc,argv,"--oss")&&has(argc,argv,"--local-provider")&&has(argc,argv,"ollama"));
        CHECK(!getenv("CLOSURE_BRIDGE_TOKEN"));
        char url[96];
        snprintf(url,sizeof(url),"http://127.0.0.1:%d/v1",port);
        CHECK(getenv("CODEX_OSS_BASE_URL")&&!strcmp(getenv("CODEX_OSS_BASE_URL"),url));
        CHECK(local_connection(port));
    }
    if(!strncmp(prompt,"network ",8)){
        int port,other;
        CHECK(sscanf(prompt,"network %d %d",&port,&other)==2);
        CHECK(!local_connection(other));
        if(port) {
            char url[96];
            snprintf(url,sizeof(url),"http://127.0.0.1:%d/sandbox_nonce_1234%s",port,codex?"/v1":"");
            const char *token=getenv(codex?"CLOSURE_BRIDGE_TOKEN":"ANTHROPIC_AUTH_TOKEN");
            CHECK(token&&!strcmp(token,"stub_token53_only1"));
            if(codex) {
                char setting[196];
                snprintf(setting,sizeof(setting),"model_providers.closure_gateway.base_url=\"%s\"",url);
                CHECK(has(argc,argv,setting));
                CHECK(has(argc,argv,"model_providers.closure_gateway.wire_api=\"responses\""));
            } else {
                CHECK(getenv("ANTHROPIC_BASE_URL")&&!strcmp(getenv("ANTHROPIC_BASE_URL"),url));
            }
            CHECK(local_connection(port));
        }
    }
    fputs("private-host-text\n",stderr);
    if(!strcmp(prompt,"crash"))raise(SIGKILL);
    if(!strcmp(prompt,"exit"))return 19;
    if(!strcmp(prompt,"authentication")){ fputs("authentication failed\n",stderr);return 1; }
    if(!strcmp(prompt,"overflow")){ for(int i=0;i<100000;i++) puts("private-host-text");return 0; }
    if(!strcmp(prompt,"malformed")){puts("garbage");return 0;}
    if(!strcmp(prompt,"late")){signal(SIGTERM,SIG_IGN);sleep(30);}
    if(!strcmp(prompt,"drift"))session="00000000-0000-4000-8000-000000000042";
    FILE *f=fopen("src/demo.txt","r");
    CHECK(f&&fgetc(f)=='o');
    fclose(f);
    CHECK(!put("src/demo.txt","forbidden"));
    CHECK(!put("new.txt","forbidden"));
    const char *patch=resume?"--- a/src/demo.txt\\n+++ b/src/demo.txt\\n@@ -1 +1 @@\\n-old\\n+continued\\n":
        "--- a/src/demo.txt\\n+++ b/src/demo.txt\\n@@ -1 +1 @@\\n-old\\n+new\\n";
    if(!strcmp(prompt,"echo_token"))patch="--- a/src/demo.txt\\n+++ b/src/demo.txt\\n@@ -1 +1 @@\\n-old\\n+test_credential_123\\n";
    if(!strcmp(prompt,"extra"))patch="--- a/src/demo.txt\\n+++ b/src/demo.txt\\n@@ -1 +1 @@\\n-old\\n+new\\nextra";
    if(!strcmp(prompt,"link"))patch="--- a/../outside\\n+++ b/../outside\\n@@ -1 +1 @@\\n-old\\n+new\\n";
    if(!strcmp(prompt,"tool"))patch="run a tool";
    if(codex) {
        printf("{\"type\":\"thread.started\",\"thread_id\":\"%s\"}\n",session);
        puts("{\"type\":\"turn.started\"}");
        puts("{\"type\":\"item.completed\",\"item\":{\"type\":\"reasoning\",\"text\":\"private-host-text\"}}");
        printf("{\"type\":\"item.completed\",\"item\":{\"type\":\"agent_message\",\"text\":\"%s\"}}\n",patch);
        puts("{\"type\":\"turn.completed\"}");
    }else{
        printf("{\"type\":\"result\",\"subtype\":\"success\",\"is_error\":false,\"session_id\":\"%s\",\"result\":\"%s\"}\n",session,patch);
    }
    return 0;
}

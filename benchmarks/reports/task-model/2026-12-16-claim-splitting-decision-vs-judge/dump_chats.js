const {DatabaseSync}=require("node:sqlite");const db=new DatabaseSync("/data/tinywebui.db",{readOnly:true});
const chats=db.prepare("select id, model, title, created_at from chats where model in ('cluster','cluster-judge-no-think','tech-radar','tech-radar-nemotron') order by created_at").all();
for(const c of chats){ c.messages=db.prepare("select seq, role, content, tool_call_id, tool_calls_json, artifact_id, model, created_at from messages where chat_id=? order by seq").all(c.id); }
process.stdout.write(JSON.stringify(chats));

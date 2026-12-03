import { createServer } from "node:http";
import { resolve } from "node:path";
import { getLlama, LlamaChatSession, resolveChatWrapper, appendUserMessageToChatHistory } from "../.runtime/local-model/node_modules/node-llama-cpp/dist/index.js";

const name = process.env.LOCAL_MODEL_NAME || "Qwen2.5-0.5B-Instruct";
const modelPath = process.env.LOCAL_MODEL_PATH || ".runtime/weights/qwen2.5-modelscope.gguf";
const engine = await getLlama({ gpu: process.env.LOCAL_MODEL_CPU ? false : "metal" });
const model = await engine.loadModel({ modelPath: resolve(modelPath) });
const context = await model.createContext({ contextSize: 4096, sequences: 2 });
const chatWrapper = resolveChatWrapper(model);
let running = 0;
const waiting = new Set();

function acquire(res) {
  if (running < 2) {
    running++;
    return true;
  }
  if (waiting.size >= 32) return false;
  return new Promise(resolve => {
    const ready = () => { res.off("close", disconnected); resolve(true); };
    const disconnected = () => { waiting.delete(ready); resolve(false); };
    waiting.add(ready);
    res.once("close", disconnected);
  });
}

function release() {
  const next = waiting.values().next().value;
  if (next) {
    waiting.delete(next);
    next();
  } else {
    running--;
  }
}

function json(res, status, body) {
  res.writeHead(status, { "Content-Type": "application/json" });
  res.end(JSON.stringify(body));
}

// The local provider returns a proposal. Only the platform worker can execute it.
function nativeContract(tools, choice) {
  if (!Array.isArray(tools) || !tools.length || tools.length > 32) throw Error("Invalid tool definitions");
  const options = tools.map(({type, function: fn}) => {
    if (type !== "function" || !/^[A-Za-z0-9_-]{1,64}$/.test(fn?.name)) throw Error("Invalid function");
    const schema = fn.parameters;
    if (schema?.type !== "object") throw Error("Expected an object schema");
    return {type:"object", properties:{name:{const:fn.name},arguments:schema},required:["name","arguments"],additionalProperties:false};
  });
  if(choice && typeof choice==="object"){
    const index=tools.findIndex(t=>t.function.name===choice.function?.name);
    if(index<0) throw Error("Invalid tool choice");
    return options[index];
  }
  return {oneOf:[...options,{type:"object",properties:{answer:{type:"string"}},required:["answer"],additionalProperties:false}]};
}

const server = createServer(async (req, res) => {
  if (req.url === "/health") return json(res, 200, { ready: true });
  if (req.url === "/v1/models") return json(res, 200, { object: "list", data: [{ id: name, object: "model" }] });
  const counting = req.url === "/v1/context-tokens";
  if (req.method !== "POST" || (!counting && req.url !== "/v1/chat/completions"))
    return json(res, 404, { error: { message: "Unsupported endpoint" } });
  if (!counting && !await acquire(res)) {
    if (!res.destroyed) json(res, 429, { error: { message: "Local model queue is full" } });
    return;
  }
  let sequence;
  let session;
  try {
    let raw = "";
    req.setEncoding("utf8");
    for await (const chunk of req) {
      raw += chunk.toString();
      if (raw.length > 4_000_000) return json(res, 413, { error: { message: "Request too large" } });
    }
    const body = JSON.parse(raw);
    if (body.model !== name) return json(res, 404, { error: { message: "Unknown model" } });
    let messages = body.messages || [];
    let contract;
    if (body.tools?.length) {
      try { contract = nativeContract(body.tools, body.tool_choice); } catch {
        return json(res, 400, {error:{message:"Unsupported function specification"}});
      }
      if (body.stream) return json(res, 400, {error:{message:"Use non-streaming native tool calls"}});
      const guide = "使用工具时输出 name 和 arguments，否则用 answer 返回最终答案。工具定义：" + JSON.stringify(body.tools.map(t=>t.function));
      messages = messages[0]?.role==="system" ? [{...messages[0],content:messages[0].content+"\n"+guide},...messages.slice(1)] : [{role:"system",content:guide},...messages];
    }
    const responseSchema = body.response_format?.json_schema?.schema;
    if (responseSchema && !body.tool_choice) {
      contract = contract ? {oneOf:[...contract.oneOf, responseSchema]} : responseSchema;
    }
    const last = messages.at(-1);
    if (last?.role !== "user") return json(res, 400, { error: { message: "Last message must be from the user" } });
    const id = `chatcmpl_${crypto.randomUUID()}`;
    const created = Math.floor(Date.now() / 1000);
    const history = messages.slice(0, -1).map(item => item.role === "assistant"
      ? { type: "model", response: [String(item.content)] } : { type: item.role, text: String(item.content) });
    const evaluation = [...appendUserMessageToChatHistory(history, String(last.content)), { type: "model", response: [] }];
    const rendered = chatWrapper.generateContextState({ chatHistory: evaluation }).contextText;
    const inputTokens = rendered.tokenize(model.tokenizer).length;
    const outputTokens = Math.min(512, Number(body.max_completion_tokens || body.max_tokens || 128));
    if (counting) {
      const components = Object.fromEntries(Object.entries(body.components || {}).map(([key, text]) =>
        [key, model.tokenize(String(text)).length]));
      return json(res, 200, { input_tokens: inputTokens, context_window: context.contextSize, components });
    }
    if (inputTokens + outputTokens + 16 > context.contextSize)
      return json(res, 400, { error: { message: "Input and requested output exceed local context window" } });
    sequence = context.getSequence();
    session = new LlamaChatSession({ contextSequence: sequence, chatWrapper, autoDisposeSequence: false });
    session.setChatHistory(history);
    const stream = Boolean(body.stream);
    function chunk(choices, usage) {
      const data = { id, object: "chat.completion.chunk", created, model: name, choices, ...(usage ? { usage } : {}) };
      res.write(`data: ${JSON.stringify(data)}\n\n`);
    }
    if (stream) {
      res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" });
      chunk([{ index: 0, delta: { role: "assistant" }, finish_reason: null }]);
    }
    const grammar = contract ? await engine.createGrammarForJsonSchema(contract) : undefined;
    const result = await session.prompt(String(last.content), {
      maxTokens: outputTokens,
      temperature: 0,
      grammar,
      onTextChunk: stream ? content => chunk([{ index: 0, delta: { content }, finish_reason: null }]) : undefined,
    });
    const promptTokens = sequence.tokenMeter.usedInputTokens;
    const completionTokens = sequence.tokenMeter.usedOutputTokens;
    const usage = { prompt_tokens: promptTokens, completion_tokens: completionTokens, total_tokens: promptTokens + completionTokens };
    if (stream) {
      chunk([{ index: 0, delta: {}, finish_reason: "stop" }]);
      chunk([], usage);
      res.end("data: [DONE]\n\n");
    } else {
      let message={role:"assistant",content:result}, finishReason="stop";
      if(body.tools?.length){
        let value;try{value=JSON.parse(result);}catch{return json(res,422,{error:{message:"Incomplete structured model response"}})}
        if (typeof value.answer==="string") message.content=value.answer;
        else if(responseSchema && value.action==="step_complete") message.content=JSON.stringify(value);
        else if(body.tools.some(t=>t.function.name===value.name)){
          message={role:"assistant",content:null,tool_calls:[{id:"call_"+crypto.randomUUID(),type:"function",function:{name:value.name,arguments:JSON.stringify(value.arguments)}}]};finishReason="tool_calls";
        } else return json(res,422,{error:{message:"Invalid model function selection"}});
      }
      json(res, 200, { id, object: "chat.completion", created, model: name, usage,
        choices: [{ index: 0, message, finish_reason: finishReason }] });
    }
  } catch (error) {
    console.error(error);
    if (!res.headersSent) json(res, 500, { error: { message: "Local model inference failed" } });
    else res.end();
  } finally {
    try {
      session?.dispose({ disposeSequence: false });
    } finally {
      try {
        await sequence?.dispose();
      } finally {
        if (!counting) release();
      }
    }
  }
});

server.listen(Number(process.env.LOCAL_MODEL_PORT || 8088), "127.0.0.1", () => console.log("Local model endpoint ready"));

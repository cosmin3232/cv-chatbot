export type ChatMessage = { id: string; role: "user" | "assistant"; content: string };
export type Conversation = {
  id: string;
  title: string;
  messages: ChatMessage[];
  draft: string;
  retryMessage: ChatMessage | null;
  isLoading: boolean;
  error: string | null;
};

/** Called on a fresh page mount and every explicit New conversation action. */
export function createConversation(): Conversation {
  return {
    id: crypto.randomUUID(), title: "New conversation", messages: [],
    draft: "", retryMessage: null, isLoading: false, error: null,
  };
}

export function messageForSend(conversation: Conversation): ChatMessage {
  const content = conversation.draft.trim();
  if (conversation.retryMessage?.content === content) return conversation.retryMessage;
  return { id: crypto.randomUUID(), role: "user", content };
}

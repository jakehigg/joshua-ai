// Person ids. The backend (viewer_api/chat.py) keeps the same pattern.
export const PERSON_ID = /^[a-z][a-z0-9-]{0,31}$/;

// Two ids are reserved, because the chat holds two addresses of its own:
// `/chat/w/<slug>` is a workspace, and `/chat/new` is the page that makes one.
// Neither is ever the chat of a person.
export const RESERVED_PEOPLE = ["w", "new"];

export function validPerson(person: string): boolean {
  return PERSON_ID.test(person) && !RESERVED_PEOPLE.includes(person);
}

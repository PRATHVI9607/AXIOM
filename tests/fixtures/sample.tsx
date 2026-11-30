import React from 'react';

export function Button({ label }: { label: string }) {
  const onClick = () => track(label);
  return <button onClick={onClick}>{label}</button>;
}

const Card = () => <div><Button label="x" /></div>;

function track(s: string) {
  console.log(s);
}

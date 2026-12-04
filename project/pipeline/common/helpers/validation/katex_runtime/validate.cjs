'use strict';
const katex = require('katex');
// Recognizes the frontend's math forms; unfinished math must not become frozen text.
const options = { throwOnError: true, output: 'htmlAndMathml', trust: false, maxExpand: 1000, maxSize: 10 };
const delimiters = [['$$', '$$', true], ['\\[', '\\]', true], ['\\(', '\\)', false], ['$', '$', false]];
const explicitCommand = /^\\[a-zA-Z]+/;
const statement = /[=<>^_≤≥≠×·−±∈∪∩∅→⇒]|\\[a-zA-Z]+/;
const bareCharacters = /^[\dA-Za-z\s{}[\]()_^+\-*/=<>.,;:|!&%~'"π∞≤≥≠×·−±∈∪∩∅→⇒]+$/;
function escaped(s, index) { let n=0; for(let i=index-1;i>=0&&s[i]==='\\';i--)n++; return n%2!==0; }
function bareMath(s) {
  // A broken group in an explicit TeX expression must reach the parser, not
  // silently fall back to prose because the frontend cannot recognize it.
  if (explicitCommand.test(s)) return true;
  if (s.startsWith('\\')||!statement.test(s)) return false;
  const pattern=/\\(?:text|textrm|textbf|textit|operatorname)\s*\{/g;
  let result='',cursor=0,match;
  while((match=pattern.exec(s))){result+=s.slice(cursor,match.index);let d=1,end=pattern.lastIndex;while(end<s.length&&d>0){if(!escaped(s,end)){if(s[end]==='{')d++;if(s[end]==='}')d--;}end++;}cursor=end;pattern.lastIndex=end;}
  result=(result+s.slice(cursor)).replace(/\\(?:begin|end)\{(?:cases|aligned|align\*?|gathered|matrix|pmatrix|bmatrix)\}/g,'').replace(/\\(?:[a-zA-Z]+|[\\{}()[\]|,;! ])/g,'');
  return result.trim()===''||(bareCharacters.test(result)&&!/[A-Za-z]{2,}/.test(result));
}
function segments(source) {
  const found=[];let cursor=0;
  while(cursor<source.length){
    const delimiter=delimiters.find(d=>source.startsWith(d[0],cursor));
    if(delimiter&&!escaped(source,cursor)){
      const start=cursor+delimiter[0].length;let end=source.indexOf(delimiter[1],start);
      while(end!==-1&&(escaped(source,end)||(delimiter[1]==='$'&&(source[end-1]==='$'||source[end+1]==='$'))))end=source.indexOf(delimiter[1],end+delimiter[1].length);
      if(end!==-1){found.push({value:source.slice(start,end),displayMode:delimiter[2]});cursor=end+delimiter[1].length;continue;}
      const tail=source.slice(start).trim();
      // A single currency/prose dollar is text. Explicit math delimiters or
      // mathematical syntax following '$' indicate an unfinished formula.
      if(delimiter[0]!=='$'||statement.test(tail)||/^[A-Za-zπθ]$/.test(tail)) found.push({invalid:true});
      cursor+=delimiter[0].length;continue;
    }
    if(cursor===0||source[cursor-1]==='\n'){
      const next=source.indexOf('\n',cursor),end=next===-1?source.length:next;
      const line=source.slice(cursor,end),expression=line.trim();
      if(bareMath(expression)){found.push({value:expression,displayMode:true});cursor+=line.indexOf(expression)+expression.length;continue;}
    }
    cursor++;
  }
  return found;
}
const chunks=[];let size=0;
process.stdin.on('data',chunk=>{size+=chunk.length;if(size>1048576)process.exit(2);chunks.push(chunk);});
process.stdin.on('end',()=>{
  try {
    const batch=JSON.parse(Buffer.concat(chunks).toString('utf8'));
    if(!Array.isArray(batch)||batch.length>4096||katex.version!=='0.16.22')process.exit(2);
    const issues=[];let count=0;
    for(const entry of batch){
      if(typeof entry.text!=='string'||typeof entry.path!=='string')process.exit(2);
      const formulas=entry.math?[{value:entry.text,displayMode:!!entry.displayMode}]:segments(entry.text);
      for(const formula of formulas){
        if(++count>4096)process.exit(2);
        if(formula.invalid){if(issues.length<30)issues.push(entry.path);continue;}
        try { katex.renderToString(formula.value,{...options,displayMode:formula.displayMode}); }
        catch(error){if(!(error instanceof katex.ParseError))throw error;if(issues.length<30)issues.push(entry.path);}
      }
    }
    process.stdout.write(JSON.stringify({version:katex.version,issues:[...new Set(issues)]}));
  }catch(error){process.exitCode=2;}
});

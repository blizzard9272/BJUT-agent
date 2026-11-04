import test from 'node:test';
import assert from 'node:assert/strict';
import {waitForUniqueCategorySource} from '../src/category-source.mjs';

test('waits for the demonstrated More action instead of taking an early legacy title action',async()=>{
  const frame={},page={waitForTimeout:async()=>{}},category='学校工作信息';let attempts=0;
  const result=await waitForUniqueCategorySource({page,category,isBound:()=>true,
    recognizedList:async()=>null,resolve:async()=>({frames:[],categories:[{name:category,status:'available',
      action:{kind:++attempts===1?'href':'more_control',frame}}]})});
  assert.equal(attempts,2);assert.equal(result.source.frame,frame);
});
test('rejects competing frames, stale bindings, and a legacy-only action',async()=>{
  const page={waitForTimeout:async()=>{}},category='教学通告',frame={};
  const value={page,category,attempts:1,isBound:()=>true,recognizedList:async()=>category,
    resolve:async()=>({frames:[{bound:true,frame},{bound:true,frame:{}}],categories:[]})};
  assert.equal((await waitForUniqueCategorySource(value)).error,'entry_locator_stale_or_ambiguous');
  assert.equal((await waitForUniqueCategorySource({...value,isBound:()=>false})).error,'entry_target_not_found');
  assert.equal((await waitForUniqueCategorySource({...value,recognizedList:async()=>null,
    resolve:async()=>({frames:[],categories:[{name:category,status:'available',action:{kind:'href',frame}}]})})).error,'entry_target_not_found');
});

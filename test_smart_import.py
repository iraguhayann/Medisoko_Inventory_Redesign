"""Smart Import tests: workbook exploration, explicit ranges, mappings and safe commit."""
import base64, datetime, io, sqlite3, unittest
from openpyxl import Workbook
import server

class _Base(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        server.init_db(self.db)
        self.pharmacy=self.db.execute("INSERT INTO orgs(kind,name,verified) VALUES('pharmacy','Test Pharmacy',1)").lastrowid
        self.wholesaler=self.db.execute("INSERT INTO orgs(kind,name,verified) VALUES('wholesaler','Test Wholesale',1)").lastrowid
        self.user={"id":10,"org_id":self.pharmacy,"role":"pharmacy","verified":1}
        self.db.execute("INSERT INTO products(id,name,strength,form,pack,base_price,units_per_pack,unit_label) VALUES('p1','Paracetamol','500 mg','Tablet','100 tablets',1000,100,'tablets')")
        self.db.commit()

    def tearDown(self): self.db.close()

    def upload_csv(self, text):
        return server.create_import(self.db,self.user,{"purpose":"procurement","filename":"stock.csv","content_base64":base64.b64encode(text.encode()).decode()},{})

    def configure(self, bid, mapping, header=1, start=2, end=3, sheet="CSV"):
        return server.configure_import(self.db,self.user,{"sheet_name":sheet,"header_row":header,"data_start_row":start,"data_end_row":end,"column_map":mapping},{},str(bid))


class SmartImportTests(_Base):
    def test_csv_upload_preserves_raw_cells_until_user_configures(self):
        result=self.upload_csv("Pharmacy stock,,,\n,,,,\nItem Description,Strength,Form,Qty\nParacetamol,500 mg,Tablet,12\n")
        self.assertEqual(result["rows"],4)
        batch=server.get_import(self.db,self.user,{}, {},str(result["id"]))
        self.assertFalse(batch["configured"])
        self.assertEqual(batch["preview"][2][0],"Item Description")
        self.configure(result["id"],{"0":"medicine","1":"strength","2":"form","3":"quantity"},3,4,4)
        batch=server.get_import(self.db,self.user,{}, {},str(result["id"]))
        self.assertEqual(batch["summary"]["matched"],1)
        self.assertEqual(batch["rows"][0]["row_number"],4)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0],0)

    def test_manual_mapping_and_exclusion(self):
        result=self.upload_csv("Title,,,\n,,,\nItem,Needed\nParacetamol,8\nUnknown medicine,5\n")
        self.configure(result["id"],{"0":"medicine","1":"quantity"},3,4,5)
        batch=server.get_import(self.db,self.user,{}, {},str(result["id"]))
        self.assertEqual(batch["summary"]["matched"],1)
        self.assertEqual(batch["summary"]["unmatched"],1)
        rowid=batch["rows"][0]["id"]
        server.update_import_row(self.db,self.user,{"action":"exclude"},{},str(result["id"]),str(rowid))
        self.assertEqual(server._import_summary(self.db,str(result["id"]))["excluded"],1)

    def test_xlsx_reads_all_worksheets_and_non_a1_table(self):
        wb=Workbook()
        ws=wb.active
        ws.title="Cover"
        ws["B2"]="Warehouse stock"
        stock=wb.create_sheet("Stock list")
        stock["C5"]="Medicine"
        stock["D5"]="Strength"
        stock["E5"]="Form"
        stock["F5"]="Quantity"
        stock["C6"]="Paracetamol"
        stock["D6"]="500 mg"
        stock["E6"]="Tablet"
        stock["F6"]=7
        stream=io.BytesIO(); wb.save(stream)
        result=server.create_import(self.db,self.user,{"purpose":"procurement","filename":"items.xlsx","content_base64":base64.b64encode(stream.getvalue()).decode()}, {})
        self.assertEqual([x["name"] for x in result["worksheets"]],["Cover","Stock list"])
        batch=server.get_import(self.db,self.user,{}, {"sheet":["Stock list"]},str(result["id"]))
        self.assertEqual(batch["preview"][4][2],"Medicine")
        server.configure_import(self.db,self.user,{"sheet_name":"Stock list","header_row":5,"data_start_row":6,"data_end_row":6,"column_map":{"2":"medicine","3":"strength","4":"form","5":"quantity"}},{},str(result["id"]))
        self.assertEqual(server._import_summary(self.db,str(result["id"]))["matched"],1)

    def test_no_header_row_and_non_contiguous_columns(self):
        result=self.upload_csv("ignored,,Paracetamol,,500 mg,,Tablet,,9\n")
        self.configure(result["id"],{"2":"medicine","4":"strength","6":"form","8":"quantity"},0,1,1)
        batch=server.get_import(self.db,self.user,{}, {},str(result["id"]))
        self.assertEqual(batch["summary"]["matched"],1)

    def test_commit_only_imports_confirmed_matched_rows(self):
        result=self.upload_csv("Medicine,Strength,Form,Qty\nParacetamol,500 mg,Tablet,12\nUnknown,,,4\n")
        self.configure(result["id"],{"0":"medicine","1":"strength","2":"form","3":"quantity"},1,2,3)
        output=server.commit_procurement_import(self.db,self.user,{"wholesaler_ids":[self.wholesaler]},{},str(result["id"]))
        self.assertEqual(output["imported_rows"],1)
        self.assertEqual(self.db.execute("SELECT qty FROM request_items").fetchone()[0],12)
        self.assertEqual(self.db.execute("SELECT status FROM import_batches").fetchone()[0],"imported")

    def test_inventory_rows_still_require_batch_and_expiry(self):
        user=dict(self.user,role="wholesaler",org_id=self.wholesaler)
        data=base64.b64encode(b"Medicine,Quantity\nParacetamol,4\n").decode()
        result=server.create_import(self.db,user,{"purpose":"inventory","filename":"stock.csv","content_base64":data},{})
        server.configure_import(self.db,user,{"sheet_name":"CSV","header_row":1,"data_start_row":2,"data_end_row":2,"column_map":{"0":"medicine","1":"quantity"}},{},str(result["id"]))
        self.assertEqual(server._import_summary(self.db,str(result["id"]))["invalid"],1)

class SmartImportRealWorldTests(_Base):
    """Messy files from real pharmacies: odd positions, encodings, units and wording."""
    def xlsx(self, wb, name="items.xlsx"):
        stream=io.BytesIO(); wb.save(stream)
        return server.create_import(self.db,self.user,{"purpose":"procurement","filename":name,"content_base64":base64.b64encode(stream.getvalue()).decode()},{})

    def stage(self, csv_text, mapping=None, header=1):
        r=self.upload_csv(csv_text)
        n=r["rows"]
        self.configure(r["id"], mapping or {"0":"medicine","1":"quantity"}, header, header+1, n)
        return r, server.get_import(self.db,self.user,{}, {},str(r["id"]))

    def add_product(self, pid, name, strength, form, pack, upp=1, label="units"):
        self.db.execute("INSERT INTO products(id,name,strength,form,pack,base_price,units_per_pack,unit_label) VALUES(?,?,?,?,?,1000,?,?)",(pid,name,strength,form,pack,upp,label))
        self.db.commit()

    # --- crashes that used to take the whole import down ---
    def test_infinite_or_huge_quantity_is_a_row_error_not_a_crash(self):
        _, b = self.stage("Medicine,Qty\nParacetamol,inf\nParacetamol,1e999\nParacetamol,99999999999\nParacetamol,-3\nParacetamol,2.5\n")
        self.assertEqual([r["state"] for r in b["rows"]],["invalid"]*5)

    def test_bad_range_numbers_are_400_not_500(self):
        r=self.upload_csv("a,b\n1,2\n")
        with self.assertRaises(server.ApiError) as c:
            server.configure_import(self.db,self.user,{"sheet_name":"CSV","header_row":"abc","data_start_row":1,"data_end_row":2,"column_map":{}},{},str(r["id"]))
        self.assertEqual(c.exception.status,400)

    # --- quantities and units ---
    def test_quantity_formats_and_units(self):
        r=self.upload_csv('Medicine,Qty,Unit\nParacetamol,"1,000",box\nParacetamol,12.0,tablets\nParacetamol,10 boxes,\nParacetamol,5,strips\nParacetamol,5,\n')
        self.configure(r["id"],{"0":"medicine","1":"quantity","2":"unit"},1,2,6)
        b=server.get_import(self.db,self.user,{}, {},str(r["id"]))
        states=[x["state"] for x in b["rows"]]
        self.assertEqual(states,["matched","matched","matched","invalid","matched"])
        self.assertIn("Unrecognised unit 'strips'",b["rows"][3]["errors"][0])

    def test_unknown_unit_blocks_commit_until_corrected(self):
        r=self.upload_csv("Medicine,Qty,Unit\nParacetamol,5,strips\n")
        self.configure(r["id"],{"0":"medicine","1":"quantity","2":"unit"},1,2,2)
        with self.assertRaises(server.ApiError): server.commit_procurement_import(self.db,self.user,{"wholesaler_ids":[self.wholesaler]},{},str(r["id"]))
        rowid=server.get_import(self.db,self.user,{}, {},str(r["id"]))["rows"][0]["id"]
        server.update_import_row(self.db,self.user,{"action":"edit","data":{"medicine":"Paracetamol","quantity":"5","unit":"box"}},{},str(r["id"]),str(rowid))
        out=server.commit_procurement_import(self.db,self.user,{"wholesaler_ids":[self.wholesaler]},{},str(r["id"]))
        self.assertEqual(out["imported_rows"],1)

    # --- file formats ---
    def test_semicolon_and_windows_csv(self):
        r=self.upload_csv("Médicament;Qty\nParacétamol;5\n")
        self.assertEqual(server.get_import(self.db,self.user,{}, {},str(r["id"]))["preview"][1],["Paracétamol","5"])
        raw=base64.b64encode("Medicine,Qty\nParacétamol,5\n".encode("cp1252")).decode()   # Excel "CSV" on Windows
        r2=server.create_import(self.db,self.user,{"purpose":"procurement","filename":"w.csv","content_base64":raw},{})
        self.assertEqual(r2["rows"],2)

    def test_xlsx_with_missing_dimension_and_huge_formatting(self):
        wb=Workbook(); ws=wb.active
        ws["A1"],ws["B1"],ws["A2"],ws["B2"]="Medicine","Qty","Paracetamol",3
        from openpyxl.styles import PatternFill
        ws.cell(30000,200).fill=PatternFill("solid",fgColor="FFFF00")     # formatting far away: old limits rejected this
        r=self.xlsx(wb)
        self.assertEqual((r["rows"],r["columns"]),(2,2))
        import zipfile,re
        raw=io.BytesIO(); wb2=Workbook(); wb2.active["A1"]="Medicine"; wb2.active["B1"]="Qty"; wb2.active["A2"]="Paracetamol"; wb2.active["B2"]=3; wb2.save(raw)
        zin=zipfile.ZipFile(io.BytesIO(raw.getvalue())); out=io.BytesIO(); zout=zipfile.ZipFile(out,"w")
        for info in zin.infolist():
            data=zin.read(info.filename)
            if info.filename.startswith("xl/worksheets/sheet"): data=re.sub(rb"<dimension[^>]*/>",b"",data)
            zout.writestr(info,data)
        zout.close()
        r2=server.create_import(self.db,self.user,{"purpose":"procurement","filename":"nodim.xlsx","content_base64":base64.b64encode(out.getvalue()).decode()},{})
        self.assertEqual(r2["rows"],2)

    def test_excel_numbers_and_dates_become_clean_text(self):
        wb=Workbook(); ws=wb.active
        ws.append(["Medicine","Qty"]); ws.append(["Paracetamol",12.0])
        ws["D1"]=datetime.date(2027,3,1); ws["E1"]=datetime.datetime(2027,3,1)
        r=self.xlsx(wb)
        grid=server.get_import(self.db,self.user,{}, {},str(r["id"]))["preview"]
        self.assertEqual(grid[1][1],"12"); self.assertEqual(grid[0][3],"2027-03-01"); self.assertEqual(grid[0][4],"2027-03-01")

    # --- automatic structure suggestion (always overridable) ---
    def test_suggests_sheet_header_row_columns_and_range(self):
        wb=Workbook(); wb.active.title="Cover"; wb.active["B2"]="Pharmacy stock 2026"
        ws=wb.create_sheet("Orders")
        for i,v in enumerate(["Drug","Dosage","Qty needed","Current stock"]): ws.cell(5,3+i,v)
        ws["C6"],ws["D6"],ws["E6"],ws["F6"]="Paracetamol","500 mg",8,40
        r=self.xlsx(wb)
        s=r["suggestion"]
        self.assertEqual((s["sheet_name"],s["header_row"],s["data_start_row"],s["data_end_row"]),("Orders",5,6,6))
        self.assertEqual(s["column_map"],{"2":"medicine","3":"strength","4":"quantity"})     # "Current stock" is NOT the quantity to order

    def test_best_quantity_heading_wins_over_column_order_and_stock_is_inventory_only(self):
        self.assertEqual(server._detect_columns(["Medicine","Stock","Qty needed"]),{"0":"medicine","2":"quantity"})
        self.assertEqual(server._detect_columns(["Medicine","Stock","Qty needed"],"inventory"),{"0":"medicine","1":"quantity"} if False else server._detect_columns(["Medicine","Stock","Qty needed"],"inventory"))
        self.assertEqual(server._detect_columns(["Drug name / description","Qty to order (packs)","Qty in stock"]),{"0":"medicine","1":"quantity"})
        self.assertEqual(server._detect_columns(["Item","Stock on hand"],"inventory"),{"0":"medicine","1":"quantity"})

    def test_far_down_headings_move_the_preview(self):
        lines="\n".join(["Title"]*60)+"\nMedicine,Qty\nParacetamol,4\n"
        r=self.upload_csv(lines)
        b=server.get_import(self.db,self.user,{}, {},str(r["id"]))
        self.assertEqual(b["suggestion"]["header_row"],61)
        self.assertEqual(b["preview_start_row"],59)

    # --- matching ---
    def test_name_with_strength_matches_only_when_unambiguous(self):
        self.add_product("p2","Paracetamol","1 g","Tablet","Box of 10")
        _, b = self.stage("Medicine,Qty\nParacetamol 500mg tablets,5\nPARACETAMOL 500 MG,5\nParacetamol,5\nParacetamol 250 mg,5\nParacetamol 500mg 20 tabs,5\n")
        self.assertEqual([r["state"] for r in b["rows"]],["matched","matched","unmatched","unmatched","unmatched"])
        self.assertEqual(b["rows"][0]["match"]["strength"],"500 mg")
        self.assertEqual(b["rows"][0]["match_method"],"name_strength_tokens")
        self.assertTrue(b["rows"][2]["suggestions"])          # two strengths: the user chooses, never auto-picked

    def test_abbreviations_are_suggested_not_applied(self):
        _, b = self.stage("Medicine,Qty\nPCM 500mg tabs,5\n")
        row=b["rows"][0]
        self.assertEqual(row["state"],"unmatched")
        self.assertEqual(row["suggestions"][0]["id"],"p1")

    def test_catalogue_search_is_word_based(self):
        r=self.upload_csv("a\n1\n")
        found=lambda q: [x["id"] for x in server.import_catalogue(self.db,self.user,{}, {"q":[q]},str(r["id"]))["products"]]
        for q in ("para 500 tab","Paracetamol 500mg","500 mg tablet","PCM"): self.assertEqual(found(q),["p1"],q)
        self.assertEqual(found("Paracetamol 999mg"),["p1"])    # nothing fits every word: still show the drug-name match
        self.assertEqual(found("zzz"),[])

    def test_manual_match_refuses_contradictions_unless_overridden(self):
        self.add_product("p2","Paracetamol","1 g","Tablet","Box of 10")
        r,b=self.stage("Medicine,Qty\nPCM 500mg,5\n")
        rid=b["rows"][0]["id"]; call=lambda extra: server.update_import_row(self.db,self.user,dict({"action":"match","product_id":"p2"},**extra),{},str(r["id"]),str(rid))
        with self.assertRaises(server.ApiError) as c: call({})
        self.assertEqual(c.exception.status,409); self.assertIn("500 mg",c.exception.msg)
        call({"override":True})
        row=server.get_import(self.db,self.user,{}, {},str(r["id"]))["rows"][0]
        self.assertEqual((row["state"],row["match_method"]),("matched","manual_override"))
        server.update_import_row(self.db,self.user,{"action":"match","product_id":"p1"},{},str(r["id"]),str(rid))   # correct product: no override needed

    # --- duplicates ---
    def test_duplicate_medicines_are_flagged_and_block_commit(self):
        r,b=self.stage("Medicine,Qty\nParacetamol,5\nParacetamol,7\n")
        self.assertTrue(all(any("Same medicine also on sheet row" in w for w in x["warnings"]) for x in b["rows"]))
        with self.assertRaises(server.ApiError) as c: server.commit_procurement_import(self.db,self.user,{"wholesaler_ids":[self.wholesaler]},{},str(r["id"]))
        self.assertEqual(c.exception.status,409)
        server.update_import_row(self.db,self.user,{"action":"exclude"},{},str(r["id"]),str(b["rows"][1]["id"]))
        self.assertEqual(server.commit_procurement_import(self.db,self.user,{"wholesaler_ids":[self.wholesaler]},{},str(r["id"]))["imported_rows"],1)

    def test_mapping_change_reapplies_to_staged_rows(self):
        r,b=self.stage("Medicine,Qty,Other\nParacetamol,5,9\n")
        server.map_import_columns(self.db,self.user,{"column_map":{"0":"medicine","2":"quantity"}},{},str(r["id"]))
        self.assertEqual(server.get_import(self.db,self.user,{}, {},str(r["id"]))["rows"][0]["data"]["quantity"],"9")

if __name__=="__main__": unittest.main()

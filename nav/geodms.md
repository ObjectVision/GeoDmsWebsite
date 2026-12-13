<!--
  The page tree for geodms.nl, in the same syntax as a github wiki _Sidebar.md.

  It exists so the website can group the pages the way a reader of the website needs them,
  without touching the GeoDMS wiki, where the sidebar is the authors' own. Delete this file
  and the site falls back to wikis/geodms/_Sidebar.md.

  A list item that is plain text, with no link, becomes a section: the converter writes a stub
  page for it and just-the-docs fills that page with the list of its children.

  Every page that is not in this tree is still built, still reachable by url and still in the
  search index; it just does not appear in the left column. So a new wiki page has to be added
  here to show up in the menu.
-->

[[GeoDMS|Home]]

- [[Why GeoDMS?|Why GeoDMS]]
- Getting started
  * [[System Requirements|System Requirements]]
  * [[Installation Instructions|Installation Instructions]]
  * [[Folders and Placeholders|Folders and Placeholders]]
  * [[Configuration File Editor|Configuration File Editor]]
  * [[Software|Software]]
  * [[Older versions]]
  * [[Known Issues]]
  * [[License|License]]
  * [[Project wikis]]
- [[How To Model|How-To-Model]]
  * [[Configuration Basics]]
  * [[Naming Conventions]]
  * [[Good scripting practices]]
  * [[Unit]]
  * [[Data Source]]
    * [[StorageManager]]
    * [[Strategic decoupling]]
    * [[Storage names with a signature|Storage-names-with-a-signature]]
    * [[GeoDMS Default Tiling]]
    * [[Open Data]]
  * [[Expression]]
  * [[Template]]
  * [[Function|Function-definition]]
    * [[Type alias|Type-alias]]
    * [[Function signature|Function-signature]]
    * [[Generic function|Generic-function]]
    * [[Anonymous function|Anonymous-function]]
    * [[Closure]]
    * [[Variadic parameters|Variadic-parameters]]
    * [[map|Map]]
    * [[fold|Fold]]
    * [[fold_c|Fold_c]]
  * [[Visualisation Style]]
  * [[Configuration examples|Configuration examples]]
- Reference
  * [[Value Type|Value type]]
  * [[Property]]
  * [[Operators and functions|Operators and functions]]
  * [[Operator|Operator]]
    * [[Arithmetic|Arithmetic functions]]
    * [[Ordering|Ordering functions]]
    * [[Aggregation|Aggregation functions]]
    * [[Conversion|Conversion functions]]
    * [[Classify|Classify functions]]
    * [[Transcendental|Transcendental functions]]
    * [[Predicates|Predicates functions]]
    * [[Logical|Logical functions]]
    * [[Relational|Relational functions]]
      * [[pareto_optimal]]
      * [[pareto_optimal_eps]]
    * [[Selection|Selection functions]]
    * [[Rescale|Rescale functions]]
    * [[Constant|Constant functions]]
    * [[Trigonometric|Trigonometric functions]]
    * [[Geometric|Geometric functions]]
      * [[point operators]]
      * [[polygon operators]]
      * [[dms polygon operators]]
      * [[point-arc operators]]
      * [[point-polygon operators]]
      * [[arc-polygon operators]]
      * [[coordinate conversion operators]]
    * [[Network|Network functions]]
    * [[Grid|Grid functions]]
    * [[String|String functions]]
      * [[concat]]
      * [[concat_table]]
    * [[File, Folder and Read|File, Folder and Read functions]]
    * [[Unit|Unit functions]]
    * [[Matrix|Matrix functions]]
    * [[Sequence|Sequence functions]]
    * [[MetaScript|MetaScript functions]]
    * [[Allocation|Allocation functions]]
    * [[Miscellaneous|Miscellaneous functions]]
- [[User Guide|User-Guide]]
  * [[GUI|User Guide GeoDMS GUI]]
  * [[RUN|User Guide GeoDMS RUN]]
  * [[Debugging]]
  * [[Python Bindings]]
  * [[GeoDMS MCP server]]
  * [[GeoDMS AI skills]]
  * [[Restricted mode]]
  * [[Tools and Downloads]]
- Development
  * [[Compiling the GeoDMS]]
  * [[Gui scripting]]
  * [[Full test]]
  * [[Release Testing System]]

<!-- The Projects page is deliberately not in this tree. It is now a signpost to
     objectvision.nl/projects; it stays reachable by url so existing links keep working, but
     it is not a place to send anyone browsing the documentation. Note that a wiki link
     written in a comment here would still be picked up: the parser reads lines, not
     markdown structure. -->


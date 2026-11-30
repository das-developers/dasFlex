*Copied 2026-10-26 from the das2docs wiki page "Structured Sub-values for Params": https://github.com/das-developers/das2docs/wiki/Structured-Sub%E2%80%90values-for-Params*

*A DSDF Enhancement: Structured Params*

*2023-11-14 Revision incorporates feed-back from [@jbfaden](https://github.com/jbfaden)*

*2023-11-17 Revision incorporates further feed-back from [@jbfaden](https://github.com/jbfaden)*

*2026-03-15 Change 'proposal' to 'specification'; Edit for readability; Assert that all current data sources are handled*

## Context

Traditionally the das2 API has been defined by 7 HTTP GET parameters:

1. **server** Service Type
2. **dataset** Dataset selection
3. **start_time** Begin time coordinate to retrieve
4. **stop_time** End time coordinate to retrieve
5. **resolution** Max size of a time bin for server-side averaging
6. **interval** Exact time interval for model based data output
7. **params** A catch-all to pick up anything else

All HTTP GET pairs listed above have well defined values, except
for **params**, which has served as a way to pass almost[1] arbitrary strings
to readers.  Traditionally most readers have not supported nor required extra
configuration data, though as readers become more sophisticated, a simple 
"fill in the blank" style parameters field in das2 client programs such as
Autoplot can prove daunting to end users.  In order to alleviate
this problem, clients need to be able provide common GUI's controls for the
sub-values of the **params** keyword.  This specification provides a simple structure
for DSDF authors to communicate the formation of such GUIs and for das2 clients
to transmit user selections back to a server.

*[1\] das2 servers still check values to guard against shell injection attacks.
Other then these checks, values are passed through to readers unaltered.*

## Scope
In general, parameter value handling is a sophisticated thing, and would required
a much more extensive value definition paradigm than the one defined
here.  Fortunately, for current server deployments the vast majority of sub-values
fall into three categories.

1. **A Flag:** Presence or absences of a token triggers a reader option.

2. **A Value:** A user-entered value is passed to the reader.

3. **A Constrained Value:** A user-entered value is passed to the reader 
   and there are constraints on the value.

This specification covers only the three cases above. To further narrow the
scope, only common constraints are considered, so regex patterns for
constraints are not part of the spec.

New definitions for supporting structured sub-values fro the **params** 
key-word follow.

1. Sub-value definitions are provide to clients via DSDF queries, aka:
   ```
   GET SERVER_ROOT?server=dsdf&dataset=DATASET HTTP/1.0
   ```
   as defined in section 2.3 of the [das2.2.2-ICD](https://github.com/das-developers/das2docs/blob/master/das2.2.2-ICD/das2.2.2-ICD.pdf).
   
   In DSDF query responses sub-values definitions are identified via the keyword
   **param**, which may be a list keyword if more then one sub-value is defined.
   ```xml
   [00]NNNNNN<server>
     <properties 
       ...
       param_00="token0 | label0 | output0 | constraint0"
       param_01="token1 | label1 | output1 | constraint1"
       ...
     />
   </server>
   ```
   Here the keyword *param* follows the DSDF tradition of becoming a list 
   if the keyword is followed by an underscore `_` and a integer, typically
   in the range 00 to 99.

2. Since sub-values must be combined into a single value when transmitted
   in an HTTP GET query, a field separator is needed.  Traditionally this
   has been any white-space character.  However the DSDF response keyword:
   ```xml
   paramSep="value_separator_string"
   ```
   may be used to specify an alternate string.

3. Sub-value definitions in a DSDF response are composed of 1 to 4 parts,
   each separated via a pipe `|` character.  Since the server doesn't allow
   pipe characters in the value of the `params` HTTP keyword, this separator
   will not conflict with any output.  The general form is:
   ```
   token | label | output | constraint
   ```
   where **all** of *label*, *output*, and *constraint* are optional.

4. After any applicable user interaction, selected sub-values are:
   * joined, *in any order*, using the `paramSep` or by a space if `paramSep` is absent.
   * Transmitted as the value for the HTTP GET parameter named `params`
   
   After these two actions, the normal process for sending the data request
   continues, including URL encoding and addition to the HTTP request headers.

## Sub-value definition sections

The sections of a sub-value definition are expanded below.

1. **token** - The only required section is the sub-value *token* which
   shall not contain spaces and must consist of the characters:
   * a-z
   * A-Z
   * All integers
   * The characters: `.`, `_`, `-`, `+`, `:`
   This mostly a useful a name for the sub-value.  The **token** itself is
   only transmitted to the server if there is no *output* rule.

2. **label** - A human readable label for user interfaces.  This field
   may contain most any alpha-numeric, or symbol UTF-8 characters as well as
   spaces and punctuation, but not a pipe `|`.

   Two pipe characters `| |` with option intervening white-space may be
   used to skip the label, though skipping labels is not recommended.

   The character combination `\n` may be used to represent a line break for
   especially long labels.

3. **output** - A rule to define the text to transmit to the server for
   this sub-value.  If the response to the server is supposed to carry a
   user supplied value, the actual value to transmit is represented by the
   at (`@`) character in the output rule.  To be more specific, if a the
   user entered the value `512` for a sub-value then all occurrences of
   `@` in the output rule are changed to `512` and all other text in the
   output rule, after it is white-space trimmed, is transmitted as-is.

   This field is optional if there is no *constraint*.  If this section is
   empty or not provided, then the **token** is transmitted as the output.

4. **constraint** - This optional field is used to constrain the set of legal
   values that should be transmitted back to the server. It consists of two
   sub-sections:
   > *constraint type* **:** *constraint values*

   There are three recognized constraint types:

   * **option:** Provides a set of white-space separated values any *one* of which
     may be transmitted as the value.

   * **set:** Provides a set of white-space separated values *any or all* of which my
     may be transmitted as the sub-value.  The *first* element of the set is the element
     separator itself.  When multiple elements of a set are used as the value, the
     element separator must occur between each one.  Two special element separator
     escapes are provided:
        1. `NONE` - There are no separator characters between values
        2. `SPACE` - There is one space character between values.  
     
     Using a space separator for a sub-value requires that the global `paramSep` is
     provided, otherwise parsers will confuse the value separator from the sub-value
     separator.

   * **range:** Provides a continuous range of values in the form: 
     ```
     inclusive_lower_bound  exclusive_upper_bound
     ```
     which provides a 1-dimensional range. The *inclusive_lower_bound* is the 
     smallest possible value that is in the range.  The *exclusive_upper_bound*
     is the smallest possible value that is **above** the range.  No type specifier
     is provided for the range, thus clients are left to infer valid types from
     the range boundary values.

## DSDF examples

Most data sources are defined by a simple file called a DSDF (DataSource/DataSet 
Description Format).  DSDFs follow a limited set of the IDL language syntax,
including it's line-continuation syntax.  The following examples demonstrate
sub-value definitions in a DSDF file.

```idl
param_00 = 'Bx'                                        ; Single boolean flag
param_00 = 'Bx | Output only search coil X axis data'  ; Single boolean flag with a label

param_01 = 'fft_len | Time points in each DFT | --dftlen @'    ; User value without constraints
param_01 = 'fft_len | | --dftlen @'                            ; Same, but no label
param_01 = 'fft_len | Time points in each DFT | --dftlen @ '+$ ; now with a constraint
           '| range: 128 6144'  

param_02 = 'sensor | Output WBR data for sensor | @ '+$   ; Set of boolean flags, with 
           '| set: , Bx By Bz Ex Eu Ev Ew'                ; sub-separator of `,`

paramSep = ';'
```

## Transmission examples

In order to fit into the existing das2 API, all sub-values must be combined and 
transmitted together as the value of the HTTP GET parameter: `params=`.  To relate
sub-value definitions to `params=` values, translation examples are provided here.

For the examples below, assume that sub-value have been defined by these DSDF
entries:
```idl
param_00 = 'sensor | Output WBR data for sensor | @ | set: , Bx By Bz Ex Eu Ev Ew'

param_01 = 'fft_len | Time points in each DFT | --dftlen @ | range: 64 6144'

param_02 = 'slide_denom | Denominator of the slide fraction. '+$
           '2 = slide by 1/2, 4 = slide by 1/4, etc. | slide@ | range: 1 8'

param_03 = 'window | Window to apply to the waveforms, if any '+$
           '| --window @ | option: hann edge_cosine'

param_04 = 'median_filter | Take the median value of each set of N '+$
           'points prior to the FFT | --median @ | option: 3 5'

param_05 = 'attn_filter | Drop data points collected immediately after'+$
           ' a pre-amp attenuator range change'

paramSep = ';'
```
example translations follow.

1. Example: Drop data collected immediately after a hardware attenuator changes.
```
params=attn_filter
```
2. Example: Specifying a 1/2 overlap PSD for the Bx and By sensors
```
params=slide2;Bx,By
```
3. Example: Specify that DFT's are length 6144 and that we want a Hann window and a median of 3 filter
```
params=--dftlen+6144;--window+hann;--median+3
```
4. Example: Order independent.  This params value should produce the same 
output as the previous example:
```
params=--window+hann;--median+3;--dftlen+6144
```
5. Example: This value should produce the same server output as the previous 
   example, extra separators have no effect:
```
params=;;;;--window+hann;--median+3;;;;--dftlen+6144;;;;;;;;;;;;;;;;;;;;;
```

## Relationship to GUI controls

GUI controls naturally suggest themselves for the cases covered here, but for
completeness a reasonable set is suggested below.  These are only suggestions
as clients know their audience best.

* **pattern** `token | label` - A checkbox

* **pattern** `token | label | output` - A text entry field *if* the output is
  user entered data, aka it contains a `@`, otherwise a checkbox

* **pattern** `token | label | output | option:` - A single select drop list
  with 'token' as one of the entries to indicate 'no-value'.

* **pattern** `token | label | output | set:` - A multi-select drop list, or
   multiple check boxes, one for each element of the set.

* **pattern** `token | label | output | range:` - A text entry field
  with optional input validation according to the apparent data type of the
  range bounds.

According the das2 ICD, the `params=` HTTP GET parameter is not required. That
continues to be the case.  Thus all GUI controls should start with empty 
values and must be returnable to empty values even after some value has been
provided by the user.

## Error handling

In cases where a `param_XX` definition does not comply with this specification,
client programs should not attempt to create a complex GUI for erroneous
sub-value definitions.  Instead treat the sub-value as if it were a generic
text entry of the form:
```
    token | label | @
```
But use the *entire definition* as the label for the corresponding GUI control. 
The following example demonstrates fall-back sub-value handling.

* The sub-value definition below does not follow this specification because
  the *token* field contains intermediate spaces.
  ```xml
  [00]000088<stream>
    <properties
      ...
      param_00="Toggle the +5 V input line | default off"
      ...
    />
  </stream>
  ```
* Here's a possible fall-back GUI for this sub-value, assuming the user typed
  a value of `on`:
  ```
  +---------------------------------------------------------+
  |  Toggle the +5 V input line | default off*              |
  |  +--------------------------------------+               |
  |  | on                                   |               |
  |  +--------------------------------------+               |
  |                                                         |
  |  ... other GUI Form controls ...                        |
  |                                                         |
  | *This parameter definition is not well-formed, contact  |
  | <tech.contact@uni.edu> for data source updates.         |
  +---------------------------------------------------------+
  ```
* and the following would be transmitted in the `server=dataset` query:
  ```
  params=on
  ```
  which is most likely not correct, and may trigger an email message
  to a technical contact, as it should.

## Limitations and expansions

It is understood that this specification is a basic definition for constructing 
simple GUI forms and does not address data source APIs in general. It does however
cover all known das2 readers in use as of Spring 2026. 

Furthermore, like all das2 specifications, this specification represents a minimal
set of requirements.  Expansions are not restricted.  For example, the use of
additional sections in addition the four defined here:
>   *token* **|** *label* **|** *output*  **|** *constraint*

is permissible, though clients and servers are free to ignore sections beyond
the first four.  

Overall this specification requires the *label* field to do a fair bit of
work.  It needs to explain the consequences of various input values and even define
any defaults that exist if the sub-value is not sent to the server at all.  Thus,
as an expansion, servers and clients could exchange structured *label* fields
so long as these are also human readable.

Finally, other keywords could be defined to carry additional structured sub-value
information, so long as these do not conflict with `param_XX` and `paramSep` as
defined here.
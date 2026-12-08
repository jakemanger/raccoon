# A clean shell for filming: no user config, a minimal prompt.
# film.py puts its own `raccoon` first (this checkout's code, private names hidden).
export PATH="${RACCOON_FILM_BIN:+$RACCOON_FILM_BIN:}$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
unset HISTFILE
unsetopt PROMPT_SP
PROMPT=$'%{\e[38;2;138;144;160m%}~%{\e[0m%} %{\e[38;2;118;224;170m%}❯%{\e[0m%} '
RPROMPT=''
clear
